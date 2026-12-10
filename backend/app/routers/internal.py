from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import verify_internal_launcher_secret
from app.config import GPUMode, Settings, get_settings
from app.database import get_db
from app.dependencies import get_gpu_discovery_service
from app.models import Assignment, GPUDevice, WorkspaceSession
from app.schemas import (
    SpawnerAuthorizeRequest,
    SpawnerAuthorizeResponse,
    SpawnerMarkFailedRequest,
    SpawnerMarkRunningRequest,
    SpawnerMarkRunningResponse,
    SpawnerMarkStoppedRequest,
)
from app.services.allocation import (
    AllocationError,
    authorize_spawner_launch,
    finalize_session_stopped,
    mark_session_failed,
)
from app.services.gpu_discovery import GPUDiscoveryService

router = APIRouter(
    prefix="/api/internal/spawner",
    tags=["internal-spawner"],
    dependencies=[Depends(verify_internal_launcher_secret)],
)


@router.post("/authorize", response_model=SpawnerAuthorizeResponse)
def spawner_authorize(
    payload: SpawnerAuthorizeRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    discovery: GPUDiscoveryService = Depends(get_gpu_discovery_service),
) -> SpawnerAuthorizeResponse:
    try:
        session, device, student = authorize_spawner_launch(
            db,
            settings=settings,
            discovery_service=discovery,
            username=payload.username,
            keycloak_sub=payload.keycloak_sub,
        )
    except AllocationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error_code": exc.error_code, "message": exc.message},
        ) from exc

    return SpawnerAuthorizeResponse(
        authorized=True,
        session_id=session.id,
        student_id=student.id,
        username=student.username,
        gpu_mode=settings.gpu_mode.value,
        profile_name=device.profile_name,
        device_uuid=device.device_uuid,
        attach_gpu=(settings.gpu_mode != GPUMode.SIMULATED),
        image=settings.workspace_image_for_mode,
        volume_name=session.volume_name,
    )


@router.post("/mark-running", response_model=SpawnerMarkRunningResponse)
def spawner_mark_running(
    payload: SpawnerMarkRunningRequest,
    db: Session = Depends(get_db),
) -> SpawnerMarkRunningResponse:
    now = datetime.now(timezone.utc)
    session = db.scalar(
        select(WorkspaceSession).where(WorkspaceSession.id == payload.session_id).with_for_update()
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")

    session.container_id = payload.container_id or session.container_id
    session.container_name = payload.container_name or session.container_name
    if payload.workspace_url:
        session.workspace_url = payload.workspace_url

    assignment = db.scalar(select(Assignment).where(Assignment.id == session.assignment_id))
    # Prevent start-vs-revoke/stop race condition
    if (
        session.status == "stopping"
        or session.status in ("stopped", "revoked", "expired", "failed")
        or assignment is None
        or assignment.status != "active"
        or assignment.expires_at <= now
    ):
        db.commit()
        return SpawnerMarkRunningResponse(status=session.status, should_stop=True)

    session.status = "running"
    session.running_at = session.running_at or now
    device = db.scalar(select(GPUDevice).where(GPUDevice.id == session.device_id).with_for_update())
    if device:
        device.status = "in_use"
    db.commit()
    return SpawnerMarkRunningResponse(status="running", should_stop=False)


@router.post("/mark-stopped")
def spawner_mark_stopped(
    payload: SpawnerMarkStoppedRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    session = finalize_session_stopped(db, payload.session_id, default_reason="student_stopped")
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return {"status": session.status}


@router.post("/mark-failed")
def spawner_mark_failed(
    payload: SpawnerMarkFailedRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    session = mark_session_failed(db, payload.session_id, payload.error_message)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return {"status": session.status}
