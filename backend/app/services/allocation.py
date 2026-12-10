from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import GPUMode, Settings
from app.models import (
    ACTIVE_SESSION_STATUSES,
    Assignment,
    GPUDevice,
    User,
    WorkspaceSession,
)
from app.services.audit import record_audit
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubClientInterface, JupyterHubError

logger = logging.getLogger(__name__)


class AllocationError(Exception):
    def __init__(self, error_code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.status_code = status_code


def volume_name_for_student(student: User) -> str:
    return f"campus-gpu-vol-{student.id.hex[:16]}"


def workspace_url_for_student(student: User) -> str:
    return f"/user/{student.username}/lab"


def _terminal_status_for_reason(stop_reason: str | None) -> str:
    if stop_reason == "admin_revoked":
        return "revoked"
    if stop_reason == "assignment_expired":
        return "expired"
    if stop_reason == "launch_failed":
        return "failed"
    return "stopped"


def _release_device_if_idle(db: Session, device_id: uuid.UUID) -> None:
    device = db.scalar(select(GPUDevice).where(GPUDevice.id == device_id).with_for_update())
    if device is None:
        return
    other_active = db.scalar(
        select(WorkspaceSession.id).where(
            WorkspaceSession.device_id == device_id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    )
    if other_active is None:
        device.status = "available" if device.is_present else "offline"


def finalize_session_stopped(
    db: Session,
    session_id: uuid.UUID,
    *,
    default_reason: str = "student_stopped",
) -> WorkspaceSession | None:
    now = datetime.now(timezone.utc)
    session = db.scalar(
        select(WorkspaceSession).where(WorkspaceSession.id == session_id).with_for_update()
    )
    if session is None:
        return None
    if session.status not in ACTIVE_SESSION_STATUSES:
        _release_device_if_idle(db, session.device_id)
        db.commit()
        return session

    reason = session.stop_reason or default_reason
    session.stop_reason = reason
    session.status = _terminal_status_for_reason(reason)
    session.ended_at = session.ended_at or now
    db.flush()
    _release_device_if_idle(db, session.device_id)
    db.commit()
    return session


def mark_session_failed(
    db: Session,
    session_id: uuid.UUID,
    error_message: str,
    *,
    actor: User | None = None,
) -> WorkspaceSession | None:
    now = datetime.now(timezone.utc)
    session = db.scalar(
        select(WorkspaceSession).where(WorkspaceSession.id == session_id).with_for_update()
    )
    if session is None:
        return None
    if session.status in ("stopped", "revoked", "expired", "failed"):
        _release_device_if_idle(db, session.device_id)
        db.commit()
        return session

    session.status = "failed"
    session.stop_reason = "launch_failed"
    session.error_message = error_message[:2000]
    session.ended_at = now
    db.flush()
    _release_device_if_idle(db, session.device_id)
    record_audit(
        db,
        action="session_failed",
        target_type="session",
        target_id=session.id,
        target_label=f"{session.student_id}",
        actor=actor,
        details={"error": error_message[:500]},
    )
    db.commit()
    return session


def reserve_session_for_student(
    db: Session,
    *,
    settings: Settings,
    discovery_service: GPUDiscoveryService,
    student_id: uuid.UUID,
    actor: User | None = None,
    sync_hardware: bool = True,
) -> tuple[WorkspaceSession, GPUDevice, Assignment, bool]:
    """
    Atomically reserve a GPU/MIG device for an authorized student or return
    their existing active session idempotently.
    Returns (session, device, assignment, created_new).
    """
    if sync_hardware:
        discovery_service.sync_inventory(db)
        db.commit()

    now = datetime.now(timezone.utc)

    student = db.scalar(select(User).where(User.id == student_id).with_for_update())
    if student is None:
        raise AllocationError("USER_NOT_FOUND", "Student account not found.", 404)
    if not student.is_enabled:
        raise AllocationError(
            "ACCOUNT_DISABLED",
            "Your account is disabled. Contact an administrator.",
            403,
        )

    existing = db.scalar(
        select(WorkspaceSession)
        .where(
            WorkspaceSession.student_id == student.id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
        .with_for_update()
    )
    if existing is not None:
        if existing.status == "stopping":
            raise AllocationError(
                "WORKSPACE_STOPPING",
                "Your previous workspace is still shutting down. Try again in a moment.",
                409,
            )
        assignment = db.scalar(
            select(Assignment).where(Assignment.id == existing.assignment_id).with_for_update()
        )
        device = db.scalar(
            select(GPUDevice).where(GPUDevice.id == existing.device_id).with_for_update()
        )
        if assignment is None or assignment.status != "active" or assignment.expires_at <= now:
            if assignment is not None and assignment.status == "active" and assignment.expires_at <= now:
                assignment.status = "expired"
                record_audit(
                    db,
                    action="assignment_expired",
                    target_type="assignment",
                    target_id=assignment.id,
                    target_label=student.username,
                    details={"profile_name": assignment.profile_name},
                )
            existing.status = "stopping"
            existing.stop_reason = "assignment_expired"
            db.commit()
            raise AllocationError(
                "ASSIGNMENT_EXPIRED",
                "Your GPU assignment has expired. Contact an administrator for renewal.",
                403,
            )
        if device is None or not device.is_present:
            raise AllocationError(
                "DEVICE_OFFLINE",
                "The reserved GPU device is no longer present on the server.",
                409,
            )
        db.commit()
        return existing, device, assignment, False

    assignment = db.scalar(
        select(Assignment)
        .where(Assignment.student_id == student.id, Assignment.status == "active")
        .with_for_update()
    )
    if assignment is None:
        latest = db.scalar(
            select(Assignment)
            .where(Assignment.student_id == student.id)
            .order_by(Assignment.created_at.desc())
            .limit(1)
        )
        db.commit()
        if latest and latest.status == "expired":
            raise AllocationError(
                "ASSIGNMENT_EXPIRED",
                "Your GPU assignment has expired. Contact an administrator for renewal.",
                403,
            )
        if latest and latest.status == "revoked":
            raise AllocationError(
                "ASSIGNMENT_REVOKED",
                "Your GPU assignment was revoked by an administrator.",
                403,
            )
        raise AllocationError(
            "NO_ASSIGNMENT",
            "You do not have an active GPU assignment. Ask an administrator to assign one.",
            403,
        )

    if assignment.expires_at <= now:
        assignment.status = "expired"
        record_audit(
            db,
            action="assignment_expired",
            target_type="assignment",
            target_id=assignment.id,
            target_label=student.username,
            details={"profile_name": assignment.profile_name},
        )
        db.commit()
        raise AllocationError(
            "ASSIGNMENT_EXPIRED",
            "Your GPU assignment has expired. Contact an administrator for renewal.",
            403,
        )

    active_mode = settings.gpu_mode.value
    if assignment.mode != active_mode:
        db.commit()
        raise AllocationError(
            "MODE_MISMATCH",
            f"Assignment mode '{assignment.mode}' does not match server mode '{active_mode}'.",
            409,
        )

    matching_present = db.scalar(
        select(GPUDevice.id).where(
            GPUDevice.mode == active_mode,
            GPUDevice.profile_name == assignment.profile_name,
            GPUDevice.is_present.is_(True),
            GPUDevice.status != "offline",
        ).limit(1)
    )
    if matching_present is None:
        db.commit()
        raise AllocationError(
            "DEVICE_OFFLINE",
            f"Assigned GPU profile '{assignment.profile_name}' is currently missing or offline on the host.",
            409,
        )

    # Lock an eligible available device. SKIP LOCKED prevents concurrent launches
    # from queueing behind each other for the same last device.
    device_stmt = (
        select(GPUDevice)
        .where(
            GPUDevice.mode == active_mode,
            GPUDevice.profile_name == assignment.profile_name,
            GPUDevice.is_present.is_(True),
            GPUDevice.status == "available",
        )
        .order_by(
            GPUDevice.gpu_index.asc(),
            GPUDevice.mig_device_index.asc(),
            GPUDevice.device_uuid.asc(),
        )
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    device = db.scalar(device_stmt)
    if device is None:
        db.commit()
        raise AllocationError(
            "GPU_BUSY",
            f"All '{assignment.profile_name}' GPUs are currently busy with other student workspaces.",
            409,
        )

    exclusive_key = (
        device.physical_gpu_uuid
        if active_mode == GPUMode.SPARK.value
        else device.device_uuid
    )

    # Double-check exclusive group isn't held by another active session (e.g. SPARK physical GPU)
    busy_group = db.scalar(
        select(WorkspaceSession.id).where(
            WorkspaceSession.exclusive_group_key == exclusive_key,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    )
    if busy_group is not None:
        db.commit()
        raise AllocationError(
            "GPU_BUSY",
            f"All '{assignment.profile_name}' GPUs are currently busy with other student workspaces.",
            409,
        )

    session = WorkspaceSession(
        student_id=student.id,
        assignment_id=assignment.id,
        device_id=device.id,
        exclusive_group_key=exclusive_key,
        mode=active_mode,
        status="pending",
        workspace_url=workspace_url_for_student(student),
        volume_name=volume_name_for_student(student),
        started_at=now,
    )
    device.status = "reserved"
    db.add(session)
    db.flush()

    record_audit(
        db,
        action="session_launched",
        target_type="session",
        target_id=session.id,
        target_label=f"{student.username} -> {device.device_uuid}",
        actor=actor or student,
        details={
            "student_username": student.username,
            "profile_name": assignment.profile_name,
            "device_uuid": device.device_uuid,
            "mode": active_mode,
        },
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Check if same student double-clicked concurrently
        raced_existing = db.scalar(
            select(WorkspaceSession).where(
                WorkspaceSession.student_id == student.id,
                WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
            )
        )
        if raced_existing is not None and raced_existing.status != "stopping":
            raced_dev = db.scalar(select(GPUDevice).where(GPUDevice.id == raced_existing.device_id))
            raced_assign = db.scalar(select(Assignment).where(Assignment.id == raced_existing.assignment_id))
            if raced_dev and raced_assign:
                return raced_existing, raced_dev, raced_assign, False
        logger.info("Concurrent allocation blocked by DB constraint: %s", exc)
        raise AllocationError(
            "GPU_BUSY",
            f"All '{assignment.profile_name}' GPUs are currently busy with other student workspaces.",
            409,
        ) from exc

    db.refresh(session)
    db.refresh(device)
    return session, device, assignment, True


def launch_student_workspace(
    db: Session,
    *,
    settings: Settings,
    discovery_service: GPUDiscoveryService,
    jupyterhub_client: JupyterHubClientInterface,
    student: User,
) -> tuple[WorkspaceSession, str]:
    session, device, _assignment, _created = reserve_session_for_student(
        db,
        settings=settings,
        discovery_service=discovery_service,
        student_id=student.id,
        actor=student,
    )
    url = session.workspace_url or workspace_url_for_student(student)
    if session.status == "running":
        return session, url

    try:
        hub_state = jupyterhub_client.start_server(student.username)
    except JupyterHubError as exc:
        # Ensure we didn't leave a server running in Hub before releasing reservation
        try:
            srv = jupyterhub_client.get_server_state(student.username)
            if srv.exists:
                jupyterhub_client.stop_server(student.username)
                # Leave session stopping if Hub still has an active container
                if jupyterhub_client.get_server_state(student.username).exists:
                    sess_row = db.scalar(select(WorkspaceSession).where(WorkspaceSession.id == session.id).with_for_update())
                    if sess_row:
                        sess_row.status = "stopping"
                        sess_row.stop_reason = "launch_failed"
                        sess_row.error_message = exc.message
                        db.commit()
                    raise AllocationError("LAUNCH_FAILED", exc.message, 502) from exc
        except JupyterHubError:
            pass

        mark_session_failed(db, session.id, exc.message, actor=student)
        raise AllocationError("LAUNCH_FAILED", exc.message, exc.status_code) from exc

    # Re-read session after start_server (spawner callback may have updated it)
    db.expire_all()
    refreshed = db.scalar(select(WorkspaceSession).where(WorkspaceSession.id == session.id).with_for_update())
    if refreshed is not None and refreshed.status in ("pending", "starting"):
        if hub_state == "running":
            refreshed.status = "running"
            refreshed.running_at = refreshed.running_at or datetime.now(timezone.utc)
            dev = db.scalar(select(GPUDevice).where(GPUDevice.id == refreshed.device_id).with_for_update())
            if dev:
                dev.status = "in_use"
        else:
            refreshed.status = "starting"
        db.commit()
        db.refresh(refreshed)
        return refreshed, url
    return (refreshed or session), url


def authorize_spawner_launch(
    db: Session,
    *,
    settings: Settings,
    discovery_service: GPUDiscoveryService,
    username: str,
    keycloak_sub: str | None = None,
) -> tuple[WorkspaceSession, GPUDevice, User]:
    """
    Server-side authorization called exclusively by the trusted JupyterHub spawner.
    Ignores all client-supplied device, image, or Docker options.
    """
    student = None
    if keycloak_sub:
        student = db.scalar(select(User).where(User.keycloak_sub == keycloak_sub))
    if student is None:
        student = db.scalar(select(User).where(User.username == username))
    if student is None:
        raise AllocationError("USER_NOT_FOUND", "Account is not registered in Campus GPU Lab.", 403)

    session, device, _assignment, _created = reserve_session_for_student(
        db,
        settings=settings,
        discovery_service=discovery_service,
        student_id=student.id,
        actor=student,
    )
    if session.status == "pending":
        locked = db.scalar(
            select(WorkspaceSession).where(WorkspaceSession.id == session.id).with_for_update()
        )
        if locked and locked.status == "pending":
            locked.status = "starting"
            db.commit()
            db.refresh(locked)
            session = locked

    return session, device, student


def initiate_session_stop(
    db: Session,
    *,
    jupyterhub_client: JupyterHubClientInterface,
    session_id: uuid.UUID,
    reason: str,
    actor: User | None = None,
    record_stop_audit: bool = True,
) -> WorkspaceSession:
    session = db.scalar(
        select(WorkspaceSession).where(WorkspaceSession.id == session_id).with_for_update()
    )
    if session is None:
        raise AllocationError("SESSION_NOT_FOUND", "Workspace session not found.", 404)

    student = db.scalar(select(User).where(User.id == session.student_id))
    if student is None:
        raise AllocationError("USER_NOT_FOUND", "Student not found.", 404)

    if session.status not in ACTIVE_SESSION_STATUSES:
        return session

    session.status = "stopping"
    session.stop_reason = reason
    if record_stop_audit:
        record_audit(
            db,
            action="session_stopped",
            target_type="session",
            target_id=session.id,
            target_label=f"{student.username}",
            actor=actor,
            details={"reason": reason, "device_id": str(session.device_id)},
        )
    # Device remains reserved/in_use until container stop completes
    db.commit()

    stopped_immediately = False
    try:
        stopped_immediately = jupyterhub_client.stop_server(student.username)
    except JupyterHubError as exc:
        logger.warning(
            "JupyterHub stop_server failed for %s (device stays reserved until reconciler confirms stop): %s",
            student.username,
            exc.message,
        )

    if stopped_immediately:
        finalized = finalize_session_stopped(db, session.id, default_reason=reason)
        if finalized is not None:
            return finalized

    db.refresh(session)
    return session


def revoke_assignment_and_stop(
    db: Session,
    *,
    jupyterhub_client: JupyterHubClientInterface,
    assignment_id: uuid.UUID,
    actor: User,
) -> Assignment:
    now = datetime.now(timezone.utc)
    assignment = db.scalar(
        select(Assignment).where(Assignment.id == assignment_id).with_for_update()
    )
    if assignment is None:
        raise AllocationError("ASSIGNMENT_NOT_FOUND", "Assignment not found.", 404)

    student = db.scalar(select(User).where(User.id == assignment.student_id))
    if assignment.status == "active":
        assignment.status = "revoked"
        assignment.revoked_by_id = actor.id
        assignment.revoked_at = now
        record_audit(
            db,
            action="assignment_revoked",
            target_type="assignment",
            target_id=assignment.id,
            target_label=student.username if student else str(assignment.student_id),
            actor=actor,
            details={"profile_name": assignment.profile_name, "mode": assignment.mode},
        )
        db.commit()
    else:
        db.commit()

    active_sessions = db.scalars(
        select(WorkspaceSession).where(
            WorkspaceSession.assignment_id == assignment.id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    ).all()
    for sess in active_sessions:
        initiate_session_stop(
            db,
            jupyterhub_client=jupyterhub_client,
            session_id=sess.id,
            reason="admin_revoked",
            actor=actor,
            record_stop_audit=False,
        )

    db.refresh(assignment)
    return assignment


def reconcile_state(
    db: Session,
    *,
    settings: Settings,
    discovery_service: GPUDiscoveryService,
    jupyterhub_client: JupyterHubClientInterface,
) -> dict[str, int]:
    """
    Reconcile hardware inventory, expired assignments, disabled students,
    unfinished session starts/stops, and orphaned reservations/servers.
    """
    stats = {
        "expired_assignments": 0,
        "stopped_sessions": 0,
        "failed_sessions": 0,
        "released_devices": 0,
        "orphan_servers_stopped": 0,
    }
    now = datetime.now(timezone.utc)

    # 1. Refresh hardware inventory (read-only)
    discovery_service.sync_inventory(db)
    db.commit()

    # 2. Expire active assignments past expires_at
    expired_assignments = db.scalars(
        select(Assignment)
        .where(Assignment.status == "active", Assignment.expires_at <= now)
        .with_for_update()
    ).all()
    expired_ids: list[uuid.UUID] = []
    for assign in expired_assignments:
        assign.status = "expired"
        expired_ids.append(assign.id)
        student = db.scalar(select(User).where(User.id == assign.student_id))
        record_audit(
            db,
            action="assignment_expired",
            target_type="assignment",
            target_id=assign.id,
            target_label=student.username if student else str(assign.student_id),
            details={"profile_name": assign.profile_name},
        )
        stats["expired_assignments"] += 1
    db.commit()

    if expired_ids:
        sessions_to_expire = db.scalars(
            select(WorkspaceSession).where(
                WorkspaceSession.assignment_id.in_(expired_ids),
                WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
            )
        ).all()
        for sess in sessions_to_expire:
            initiate_session_stop(
                db,
                jupyterhub_client=jupyterhub_client,
                session_id=sess.id,
                reason="assignment_expired",
                record_stop_audit=True,
            )

    # 3. Stop any active sessions for disabled students
    disabled_sessions = db.scalars(
        select(WorkspaceSession)
        .join(User, WorkspaceSession.student_id == User.id)
        .where(
            User.is_enabled.is_(False),
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    ).all()
    for sess in disabled_sessions:
        initiate_session_stop(
            db,
            jupyterhub_client=jupyterhub_client,
            session_id=sess.id,
            reason="account_disabled",
            record_stop_audit=True,
        )

    # 4. Reconcile active sessions against JupyterHub
    active_sessions = db.scalars(
        select(WorkspaceSession).where(WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES))
    ).all()
    active_usernames: set[str] = set()
    for sess in active_sessions:
        student = db.scalar(select(User).where(User.id == sess.student_id))
        if not student:
            continue
        active_usernames.add(student.username)
        try:
            srv = jupyterhub_client.get_server_state(student.username)
        except JupyterHubError as exc:
            logger.warning("Reconciler skipping JupyterHub check for %s: %s", student.username, exc.message)
            continue

        if sess.status == "stopping":
            if not srv.exists and srv.pending is None:
                finalize_session_stopped(db, sess.id, default_reason=sess.stop_reason or "reconciled_orphan")
                stats["stopped_sessions"] += 1
            else:
                try:
                    if jupyterhub_client.stop_server(student.username):
                        finalize_session_stopped(db, sess.id, default_reason=sess.stop_reason or "reconciled_orphan")
                        stats["stopped_sessions"] += 1
                except JupyterHubError:
                    pass
        elif sess.status == "running":
            if not srv.exists and srv.pending is None:
                finalize_session_stopped(db, sess.id, default_reason="reconciled_orphan")
                stats["stopped_sessions"] += 1
        elif sess.status in ("pending", "starting"):
            if srv.exists and srv.ready:
                locked = db.scalar(
                    select(WorkspaceSession).where(WorkspaceSession.id == sess.id).with_for_update()
                )
                if locked and locked.status in ("pending", "starting"):
                    locked.status = "running"
                    locked.running_at = locked.running_at or now
                    dev = db.scalar(select(GPUDevice).where(GPUDevice.id == locked.device_id).with_for_update())
                    if dev:
                        dev.status = "in_use"
                    db.commit()
            elif not srv.exists and srv.pending is None:
                age = now - sess.started_at
                if age > timedelta(seconds=settings.session_startup_timeout_seconds):
                    mark_session_failed(
                        db,
                        sess.id,
                        "Workspace failed to start before startup timeout.",
                    )
                    stats["failed_sessions"] += 1

    # 5. Stop any orphaned JupyterHub servers without an active DB session
    try:
        hub_users = jupyterhub_client.list_active_servers()
        for hub_username in hub_users:
            if hub_username not in active_usernames:
                logger.warning("Stopping orphaned JupyterHub server for user '%s'", hub_username)
                jupyterhub_client.stop_server(hub_username)
                stats["orphan_servers_stopped"] += 1
    except JupyterHubError as exc:
        logger.debug("Skipping orphan server sweep (JupyterHub unavailable): %s", exc.message)

    # 6. Release any devices marked reserved/in_use that have no active session
    active_dev_ids = set(
        db.scalars(
            select(WorkspaceSession.device_id).where(
                WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES)
            )
        ).all()
    )
    stale_devices = db.scalars(
        select(GPUDevice)
        .where(GPUDevice.status.in_(("reserved", "in_use")))
        .with_for_update()
    ).all()
    for dev in stale_devices:
        if dev.id not in active_dev_ids:
            dev.status = "available" if dev.is_present else "offline"
            stats["released_devices"] += 1
    db.commit()

    return stats
