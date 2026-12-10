from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.config import Settings, get_settings
from app.database import get_db
from app.dependencies import (
    get_gpu_discovery_service,
    get_jupyterhub_client,
    get_keycloak_admin,
)
from app.models import (
    ACTIVE_SESSION_STATUSES,
    Assignment,
    AuditLog,
    GPUDevice,
    User,
    WorkspaceSession,
)
from app.schemas import (
    AssignmentCreateRequest,
    AssignmentResponse,
    AuditLogResponse,
    GPUDeviceResponse,
    GPUProfileSummaryResponse,
    SessionResponse,
    StudentCreateRequest,
    StudentResponse,
)
from app.services.allocation import (
    AllocationError,
    initiate_session_stop,
    revoke_assignment_and_stop,
)
from app.services.audit import record_audit
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubClientInterface
from app.services.keycloak_admin import KeycloakAdminError, KeycloakAdminInterface

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _device_meta_by_profile(db: Session, mode: str) -> dict[str, GPUDevice]:
    devices = db.scalars(select(GPUDevice).where(GPUDevice.mode == mode)).all()
    return {d.profile_name: d for d in devices}


def build_assignment_response(
    assignment: Assignment,
    *,
    student: User,
    assigned_by: User | None,
    revoked_by: User | None,
    device_meta: GPUDevice | None,
) -> AssignmentResponse:
    return AssignmentResponse(
        id=assignment.id,
        student_id=assignment.student_id,
        student_username=student.username,
        student_full_name=student.full_name,
        mode=assignment.mode,
        profile_name=assignment.profile_name,
        nominal_vram_gb=device_meta.nominal_vram_gb if device_meta else None,
        compute_capacity=device_meta.compute_capacity if device_meta else None,
        is_simulated=device_meta.is_simulated if device_meta else (assignment.mode == "SIMULATED"),
        status=assignment.status,
        expires_at=assignment.expires_at,
        assigned_by_username=assigned_by.username if assigned_by else None,
        revoked_by_username=revoked_by.username if revoked_by else None,
        revoked_at=assignment.revoked_at,
        notes=assignment.notes,
        created_at=assignment.created_at,
    )


def build_session_response(
    session: WorkspaceSession,
    *,
    student: User,
    device: GPUDevice,
) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        student_id=session.student_id,
        student_username=student.username,
        student_full_name=student.full_name,
        assignment_id=session.assignment_id,
        device_id=session.device_id,
        device_uuid=device.device_uuid,
        profile_name=device.profile_name,
        nominal_vram_gb=device.nominal_vram_gb,
        compute_capacity=device.compute_capacity,
        is_simulated=device.is_simulated,
        mode=session.mode,
        status=session.status,
        stop_reason=session.stop_reason,
        workspace_url=session.workspace_url,
        container_name=session.container_name,
        volume_name=session.volume_name,
        error_message=session.error_message,
        started_at=session.started_at,
        running_at=session.running_at,
        ended_at=session.ended_at,
    )


@router.get("/students", response_model=list[StudentResponse])
def list_students(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[StudentResponse]:
    now = datetime.now(timezone.utc)
    students = db.scalars(
        select(User).where(User.role == "student").order_by(User.created_at.desc())
    ).all()

    active_assignments = {
        a.student_id: a
        for a in db.scalars(select(Assignment).where(Assignment.status == "active")).all()
        if a.expires_at > now
    }
    active_sessions = {
        s.student_id: s
        for s in db.scalars(
            select(WorkspaceSession).where(WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES))
        ).all()
    }

    results: list[StudentResponse] = []
    for st in students:
        assign = active_assignments.get(st.id)
        sess = active_sessions.get(st.id)
        results.append(
            StudentResponse(
                id=st.id,
                keycloak_sub=st.keycloak_sub,
                username=st.username,
                email=st.email,
                full_name=st.full_name,
                role=st.role,
                is_enabled=st.is_enabled,
                must_change_password=st.must_change_password,
                created_at=st.created_at,
                active_assignment_id=assign.id if assign else None,
                active_profile=assign.profile_name if assign else None,
                active_assignment_expires_at=assign.expires_at if assign else None,
                active_session_id=sess.id if sess else None,
                active_session_status=sess.status if sess else None,
            )
        )
    return results


@router.post("/students", response_model=StudentResponse, status_code=status.HTTP_201_CREATED)
def create_student(
    payload: StudentCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    kc_admin: KeycloakAdminInterface = Depends(get_keycloak_admin),
) -> StudentResponse:
    existing = db.scalar(select(User).where(User.username == payload.username))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{payload.username}' already exists.",
        )

    try:
        kc_user = kc_admin.create_user(
            username=payload.username,
            full_name=payload.full_name,
            email=payload.email,
            password=payload.temporary_password,
            role="student",
            temporary_password=True,
        )
    except KeycloakAdminError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    student = User(
        keycloak_sub=kc_user.keycloak_sub,
        username=kc_user.username,
        email=kc_user.email,
        full_name=kc_user.full_name,
        role="student",
        is_enabled=True,
        must_change_password=True,
    )
    db.add(student)
    db.flush()
    record_audit(
        db,
        action="student_created",
        target_type="user",
        target_id=student.id,
        target_label=student.username,
        actor=admin,
        details={"keycloak_sub": student.keycloak_sub, "temporary_password_required": True},
    )
    db.commit()
    db.refresh(student)

    return StudentResponse(
        id=student.id,
        keycloak_sub=student.keycloak_sub,
        username=student.username,
        email=student.email,
        full_name=student.full_name,
        role=student.role,
        is_enabled=student.is_enabled,
        must_change_password=student.must_change_password,
        created_at=student.created_at,
    )


@router.post("/students/{student_id}/enable", response_model=StudentResponse)
def enable_student(
    student_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    kc_admin: KeycloakAdminInterface = Depends(get_keycloak_admin),
) -> StudentResponse:
    student = db.scalar(select(User).where(User.id == student_id, User.role == "student"))
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")

    try:
        kc_admin.set_user_enabled(keycloak_sub=student.keycloak_sub, enabled=True)
    except KeycloakAdminError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    student.is_enabled = True
    record_audit(
        db,
        action="student_enabled",
        target_type="user",
        target_id=student.id,
        target_label=student.username,
        actor=admin,
    )
    db.commit()
    db.refresh(student)
    return StudentResponse(
        id=student.id,
        keycloak_sub=student.keycloak_sub,
        username=student.username,
        email=student.email,
        full_name=student.full_name,
        role=student.role,
        is_enabled=student.is_enabled,
        must_change_password=student.must_change_password,
        created_at=student.created_at,
    )


@router.post("/students/{student_id}/disable", response_model=StudentResponse)
def disable_student(
    student_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    kc_admin: KeycloakAdminInterface = Depends(get_keycloak_admin),
    jh_client: JupyterHubClientInterface = Depends(get_jupyterhub_client),
) -> StudentResponse:
    if student_id == admin.id:
        raise HTTPException(status_code=400, detail="Administrators cannot disable their own account.")

    student = db.scalar(select(User).where(User.id == student_id, User.role == "student"))
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")

    try:
        kc_admin.set_user_enabled(keycloak_sub=student.keycloak_sub, enabled=False)
    except KeycloakAdminError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    student.is_enabled = False
    record_audit(
        db,
        action="student_disabled",
        target_type="user",
        target_id=student.id,
        target_label=student.username,
        actor=admin,
    )
    db.commit()

    active_sessions = db.scalars(
        select(WorkspaceSession).where(
            WorkspaceSession.student_id == student.id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    ).all()
    for sess in active_sessions:
        initiate_session_stop(
            db,
            jupyterhub_client=jh_client,
            session_id=sess.id,
            reason="account_disabled",
            actor=admin,
            record_stop_audit=True,
        )

    db.refresh(student)
    return StudentResponse(
        id=student.id,
        keycloak_sub=student.keycloak_sub,
        username=student.username,
        email=student.email,
        full_name=student.full_name,
        role=student.role,
        is_enabled=student.is_enabled,
        must_change_password=student.must_change_password,
        created_at=student.created_at,
    )


@router.get("/inventory", response_model=list[GPUDeviceResponse])
def list_inventory(
    refresh: bool = Query(default=True),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
) -> list[GPUDeviceResponse]:
    if refresh:
        devices = discovery.sync_inventory(db)
        db.commit()
    else:
        devices = db.scalars(
            select(GPUDevice)
            .where(GPUDevice.mode == settings.gpu_mode.value)
            .order_by(GPUDevice.gpu_index.asc(), GPUDevice.mig_device_index.asc(), GPUDevice.device_uuid.asc())
        ).all()

    active_sessions = db.scalars(
        select(WorkspaceSession).where(WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES))
    ).all()
    session_by_device = {s.device_id: s for s in active_sessions}
    user_ids = {s.student_id for s in active_sessions}
    users_by_id = (
        {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()}
        if user_ids
        else {}
    )

    out: list[GPUDeviceResponse] = []
    for dev in devices:
        sess = session_by_device.get(dev.id)
        occupant = users_by_id.get(sess.student_id).username if (sess and sess.student_id in users_by_id) else None
        effective_status = dev.status if dev.is_present else "offline"
        out.append(
            GPUDeviceResponse(
                id=dev.id,
                mode=dev.mode,
                host=dev.host,
                device_type=dev.device_type,
                device_uuid=dev.device_uuid,
                physical_gpu_uuid=dev.physical_gpu_uuid,
                gpu_index=dev.gpu_index,
                mig_device_index=dev.mig_device_index,
                profile_name=dev.profile_name,
                nominal_vram_gb=dev.nominal_vram_gb,
                compute_capacity=dev.compute_capacity,
                is_simulated=dev.is_simulated,
                is_present=dev.is_present,
                status=effective_status,
                last_seen_at=dev.last_seen_at,
                active_student_username=occupant,
                active_session_id=sess.id if sess else None,
            )
        )
    return out


@router.get("/profiles", response_model=list[GPUProfileSummaryResponse])
def list_profiles(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
) -> list[GPUProfileSummaryResponse]:
    devices = discovery.sync_inventory(db)
    db.commit()

    grouped: dict[str, list[GPUDevice]] = defaultdict(list)
    for dev in devices:
        grouped[dev.profile_name].append(dev)

    summaries: list[GPUProfileSummaryResponse] = []
    for profile_name, items in grouped.items():
        sample = items[0]
        available_count = sum(1 for d in items if d.is_present and d.status == "available")
        reserved_count = sum(1 for d in items if d.is_present and d.status == "reserved")
        in_use_count = sum(1 for d in items if d.is_present and d.status == "in_use")
        offline_count = sum(1 for d in items if (not d.is_present) or d.status == "offline")
        summaries.append(
            GPUProfileSummaryResponse(
                profile_name=profile_name,
                mode=settings.gpu_mode.value,
                device_type=sample.device_type,
                nominal_vram_gb=sample.nominal_vram_gb,
                compute_capacity=sample.compute_capacity,
                is_simulated=sample.is_simulated,
                total_count=len(items),
                available_count=available_count,
                reserved_count=reserved_count,
                in_use_count=in_use_count,
                offline_count=offline_count,
            )
        )
    return summaries


@router.get("/assignments", response_model=list[AssignmentResponse])
def list_assignments(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[AssignmentResponse]:
    now = datetime.now(timezone.utc)
    assignments = db.scalars(select(Assignment).order_by(Assignment.created_at.desc())).all()

    # Lazily expire overdue active assignments in query response
    expired_any = False
    for assign in assignments:
        if assign.status == "active" and assign.expires_at <= now:
            assign.status = "expired"
            expired_any = True
    if expired_any:
        db.commit()

    user_ids = {
        uid
        for a in assignments
        for uid in (a.student_id, a.assigned_by_id, a.revoked_by_id)
        if uid is not None
    }
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()} if user_ids else {}
    device_meta_map = _device_meta_by_profile(db, settings.gpu_mode.value)

    return [
        build_assignment_response(
            a,
            student=users[a.student_id],
            assigned_by=users.get(a.assigned_by_id) if a.assigned_by_id else None,
            revoked_by=users.get(a.revoked_by_id) if a.revoked_by_id else None,
            device_meta=device_meta_map.get(a.profile_name),
        )
        for a in assignments
        if a.student_id in users
    ]


@router.post("/assignments", response_model=AssignmentResponse, status_code=status.HTTP_201_CREATED)
def create_assignment(
    payload: AssignmentCreateRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
) -> AssignmentResponse:
    now = datetime.now(timezone.utc)

    student = db.scalar(select(User).where(User.id == payload.student_id, User.role == "student"))
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found.")
    if not student.is_enabled:
        raise HTTPException(status_code=409, detail="Cannot assign GPU access to a disabled student.")

    devices = discovery.sync_inventory(db)
    matching = [d for d in devices if d.profile_name == payload.profile_name and d.is_present]
    if not matching:
        raise HTTPException(
            status_code=400,
            detail=f"Profile '{payload.profile_name}' is not available on this server in {settings.gpu_mode.value} mode.",
        )

    if payload.expires_at is not None:
        expires_at = payload.expires_at if payload.expires_at.tzinfo else payload.expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            raise HTTPException(status_code=400, detail="Expiry time must be in the future.")
    else:
        hours = payload.duration_hours or settings.default_assignment_hours
        expires_at = now + timedelta(hours=hours)

    # Expire any already-past-due active assignment for this student
    existing_active = db.scalar(
        select(Assignment)
        .where(Assignment.student_id == student.id, Assignment.status == "active")
        .with_for_update()
    )
    if existing_active is not None:
        if existing_active.expires_at <= now:
            existing_active.status = "expired"
            db.flush()
        else:
            raise HTTPException(
                status_code=409,
                detail="Student already has an active assignment. Revoke it before creating a new one.",
            )

    assignment = Assignment(
        student_id=student.id,
        mode=settings.gpu_mode.value,
        profile_name=payload.profile_name,
        status="active",
        expires_at=expires_at,
        assigned_by_id=admin.id,
        notes=payload.notes,
    )
    db.add(assignment)
    db.flush()
    record_audit(
        db,
        action="gpu_assigned",
        target_type="assignment",
        target_id=assignment.id,
        target_label=student.username,
        actor=admin,
        details={
            "profile_name": payload.profile_name,
            "mode": settings.gpu_mode.value,
            "expires_at": expires_at.isoformat(),
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Student already has an active assignment.",
        ) from exc

    db.refresh(assignment)
    return build_assignment_response(
        assignment,
        student=student,
        assigned_by=admin,
        revoked_by=None,
        device_meta=matching[0],
    )


@router.post("/assignments/{assignment_id}/revoke", response_model=AssignmentResponse)
def revoke_assignment(
    assignment_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    jh_client: JupyterHubClientInterface = Depends(get_jupyterhub_client),
) -> AssignmentResponse:
    try:
        assignment = revoke_assignment_and_stop(
            db,
            jupyterhub_client=jh_client,
            assignment_id=assignment_id,
            actor=admin,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    student = db.scalar(select(User).where(User.id == assignment.student_id))
    assigned_by = db.scalar(select(User).where(User.id == assignment.assigned_by_id)) if assignment.assigned_by_id else None
    device_meta = _device_meta_by_profile(db, settings.gpu_mode.value).get(assignment.profile_name)
    return build_assignment_response(
        assignment,
        student=student,
        assigned_by=assigned_by,
        revoked_by=admin,
        device_meta=device_meta,
    )


@router.get("/sessions", response_model=list[SessionResponse])
def list_sessions(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[SessionResponse]:
    sessions = db.scalars(
        select(WorkspaceSession).order_by(WorkspaceSession.started_at.desc()).limit(100)
    ).all()
    user_ids = {s.student_id for s in sessions}
    device_ids = {s.device_id for s in sessions}
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(user_ids))).all()} if user_ids else {}
    devices = {d.id: d for d in db.scalars(select(GPUDevice).where(GPUDevice.id.in_(device_ids))).all()} if device_ids else {}

    return [
        build_session_response(s, student=users[s.student_id], device=devices[s.device_id])
        for s in sessions
        if s.student_id in users and s.device_id in devices
    ]


@router.post("/sessions/{session_id}/stop", response_model=SessionResponse)
def stop_session(
    session_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    jh_client: JupyterHubClientInterface = Depends(get_jupyterhub_client),
) -> SessionResponse:
    try:
        sess = initiate_session_stop(
            db,
            jupyterhub_client=jh_client,
            session_id=session_id,
            reason="admin_stopped",
            actor=admin,
            record_stop_audit=True,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    student = db.scalar(select(User).where(User.id == sess.student_id))
    device = db.scalar(select(GPUDevice).where(GPUDevice.id == sess.device_id))
    return build_session_response(sess, student=student, device=device)


@router.get("/audit-logs", response_model=list[AuditLogResponse])
def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[AuditLogResponse]:
    rows = db.scalars(
        select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    ).all()
    return [AuditLogResponse.model_validate(r) for r in rows]
