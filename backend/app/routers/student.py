from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import require_student
from app.config import Settings, get_settings
from app.database import get_db
from app.dependencies import get_gpu_discovery_service, get_jupyterhub_client
from app.models import (
    ACTIVE_SESSION_STATUSES,
    Assignment,
    GPUDevice,
    User,
    WorkspaceSession,
)
from app.routers.admin import build_assignment_response, build_session_response
from app.schemas import (
    AssignmentResponse,
    CurrentUserResponse,
    LaunchResponse,
    SessionResponse,
    StudentDashboardResponse,
)
from app.services.allocation import (
    AllocationError,
    initiate_session_stop,
    launch_student_workspace,
)
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubClientInterface

router = APIRouter(prefix="/api/student", tags=["student"])


@router.get("/dashboard", response_model=StudentDashboardResponse)
def student_dashboard(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
) -> StudentDashboardResponse:
    now = datetime.now(timezone.utc)
    devices = discovery.sync_inventory(db)
    db.commit()

    assignment = db.scalar(
        select(Assignment)
        .where(Assignment.student_id == student.id, Assignment.status == "active")
        .order_by(Assignment.created_at.desc())
        .limit(1)
    )
    if assignment is not None and assignment.expires_at <= now:
        assignment.status = "expired"
        db.commit()

    if assignment is None:
        assignment = db.scalar(
            select(Assignment)
            .where(Assignment.student_id == student.id)
            .order_by(Assignment.created_at.desc())
            .limit(1)
        )

    session = db.scalar(
        select(WorkspaceSession)
        .where(
            WorkspaceSession.student_id == student.id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
        .limit(1)
    )
    if session is None:
        session = db.scalar(
            select(WorkspaceSession)
            .where(WorkspaceSession.student_id == student.id)
            .order_by(WorkspaceSession.started_at.desc())
            .limit(1)
        )

    device_by_id = {d.id: d for d in devices}
    device_by_profile = {d.profile_name: d for d in devices}

    assignment_resp = None
    if assignment is not None:
        assigned_by = db.scalar(select(User).where(User.id == assignment.assigned_by_id)) if assignment.assigned_by_id else None
        revoked_by = db.scalar(select(User).where(User.id == assignment.revoked_by_id)) if assignment.revoked_by_id else None
        assignment_resp = build_assignment_response(
            assignment,
            student=student,
            assigned_by=assigned_by,
            revoked_by=revoked_by,
            device_meta=device_by_profile.get(assignment.profile_name),
        )

    session_resp = None
    if session is not None:
        sess_device = device_by_id.get(session.device_id) or db.scalar(
            select(GPUDevice).where(GPUDevice.id == session.device_id)
        )
        if sess_device:
            session_resp = build_session_response(session, student=student, device=sess_device)

    has_active_session = session is not None and session.status in ACTIVE_SESSION_STATUSES
    can_stop = has_active_session and session.status != "stopping"

    if not student.is_enabled:
        availability_status = "disabled"
        can_launch = False
        status_message = "Your account has been disabled by an administrator."
    elif session is not None and session.status in ("pending", "starting", "running"):
        availability_status = "ready"
        can_launch = True
        status_message = (
            "Your JupyterLab workspace is running."
            if session.status == "running"
            else "Your JupyterLab workspace is starting up."
        )
    elif session is not None and session.status == "stopping":
        availability_status = "busy"
        can_launch = False
        status_message = "Your previous workspace is shutting down. Please wait a few seconds."
    elif assignment is None:
        availability_status = "none"
        can_launch = False
        status_message = "No GPU profile has been assigned to your account yet."
    elif assignment.status == "revoked":
        availability_status = "expired"
        can_launch = False
        status_message = "Your GPU assignment was revoked by an administrator."
    elif assignment.status == "expired" or assignment.expires_at <= now:
        availability_status = "expired"
        can_launch = False
        status_message = "Your GPU assignment has expired. Contact an administrator for access."
    elif assignment.mode != settings.gpu_mode.value:
        availability_status = "offline"
        can_launch = False
        status_message = f"Your assignment mode ({assignment.mode}) does not match the active server mode ({settings.gpu_mode.value})."
    else:
        matching_present = [
            d
            for d in devices
            if d.profile_name == assignment.profile_name and d.is_present and d.status != "offline"
        ]
        matching_available = [d for d in matching_present if d.status == "available"]
        if not matching_present:
            availability_status = "offline"
            can_launch = False
            status_message = (
                f"Assigned GPU/MIG profile '{assignment.profile_name}' is currently missing or offline on the host."
            )
        elif not matching_available:
            availability_status = "busy"
            can_launch = False
            status_message = (
                f"GPU busy: all '{assignment.profile_name}' resources are currently in use by other students."
            )
        elif session is not None and session.status == "failed" and session.error_message:
            availability_status = "ready"
            can_launch = True
            status_message = f"Previous launch failed: {session.error_message}"
        else:
            availability_status = "ready"
            can_launch = True
            status_message = f"Profile '{assignment.profile_name}' is available and ready to launch."

    return StudentDashboardResponse(
        gpu_mode=settings.gpu_mode.value,
        mode_label=settings.mode_display_label,
        is_simulation=(settings.gpu_mode.value == "SIMULATED"),
        student=CurrentUserResponse(
            id=student.id,
            keycloak_sub=student.keycloak_sub,
            username=student.username,
            email=student.email,
            full_name=student.full_name,
            role=student.role,
            is_enabled=student.is_enabled,
        ),
        assignment=assignment_resp,
        session=session_resp,
        availability_status=availability_status,
        can_launch=can_launch,
        can_stop=can_stop,
        status_message=status_message,
    )


@router.post("/sessions/launch", response_model=LaunchResponse)
def launch_workspace(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
    jh_client: JupyterHubClientInterface = Depends(get_jupyterhub_client),
) -> LaunchResponse:
    try:
        session, workspace_url = launch_student_workspace(
            db,
            settings=settings,
            discovery_service=discovery,
            jupyterhub_client=jh_client,
            student=student,
        )
    except AllocationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error_code": exc.error_code, "message": exc.message},
        ) from exc

    device = db.scalar(select(GPUDevice).where(GPUDevice.id == session.device_id))
    return LaunchResponse(
        session=build_session_response(session, student=student, device=device),
        workspace_url=workspace_url,
    )


@router.post("/sessions/stop", response_model=SessionResponse)
def stop_workspace(
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
    jh_client: JupyterHubClientInterface = Depends(get_jupyterhub_client),
) -> SessionResponse:
    session = db.scalar(
        select(WorkspaceSession).where(
            WorkspaceSession.student_id == student.id,
            WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
    )
    if session is None:
        raise HTTPException(status_code=404, detail="No active workspace session found.")

    try:
        updated = initiate_session_stop(
            db,
            jupyterhub_client=jh_client,
            session_id=session.id,
            reason="student_stopped",
            actor=student,
            record_stop_audit=True,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    device = db.scalar(select(GPUDevice).where(GPUDevice.id == updated.device_id))
    return build_session_response(updated, student=student, device=device)


@router.get("/sessions/{session_id}", response_model=SessionResponse)
def get_my_session(
    session_id: uuid.UUID,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
) -> SessionResponse:
    session = db.scalar(select(WorkspaceSession).where(WorkspaceSession.id == session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="Workspace session not found.")
    if session.student_id != student.id:
        raise HTTPException(status_code=403, detail="Access denied: you do not own this workspace session.")
    device = db.scalar(select(GPUDevice).where(GPUDevice.id == session.device_id))
    return build_session_response(session, student=student, device=device)


@router.get("/assignments/{assignment_id}", response_model=AssignmentResponse)
def get_my_assignment(
    assignment_id: uuid.UUID,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
) -> AssignmentResponse:
    assignment = db.scalar(select(Assignment).where(Assignment.id == assignment_id))
    if assignment is None:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    if assignment.student_id != student.id:
        raise HTTPException(status_code=403, detail="Access denied: you do not own this assignment.")
    device_meta = db.scalar(
        select(GPUDevice)
        .where(GPUDevice.mode == assignment.mode, GPUDevice.profile_name == assignment.profile_name)
        .limit(1)
    )
    assigned_by = db.scalar(select(User).where(User.id == assignment.assigned_by_id)) if assignment.assigned_by_id else None
    revoked_by = db.scalar(select(User).where(User.id == assignment.revoked_by_id)) if assignment.revoked_by_id else None
    return build_assignment_response(
        assignment,
        student=student,
        assigned_by=assigned_by,
        revoked_by=revoked_by,
        device_meta=device_meta,
    )
