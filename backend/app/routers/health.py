from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import GPUMode, Settings, get_settings
from app.database import get_db
from app.models import User
from app.schemas import CurrentUserResponse, SystemInfoResponse

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@router.get("/system/info", response_model=SystemInfoResponse)
def system_info(settings: Settings = Depends(get_settings)) -> SystemInfoResponse:
    mode = settings.gpu_mode
    if mode == GPUMode.SIMULATED:
        isolation_notice = (
            "Simulation mode: Student workspaces run as CPU-only containers with simulated B200 profiles. "
            "Hardware CUDA isolation and per-slice VRAM limits require an NVIDIA B200 in B200_MIG mode."
        )
    elif mode == GPUMode.SPARK:
        isolation_notice = (
            "DGX Spark mode: Single-user-per-physical-GPU exclusivity via NVIDIA Container Toolkit UUID attachment. "
            "Concurrent multi-slice VRAM isolation requires an NVIDIA B200 in B200_MIG mode."
        )
    else:
        isolation_notice = (
            "B200 MIG mode: Read-only discovery of administrator-configured MIG instances with hardware UUID enforcement."
        )

    return SystemInfoResponse(
        gpu_mode=mode.value,
        mode_label=settings.mode_display_label,
        is_simulation=(mode == GPUMode.SIMULATED),
        isolation_notice=isolation_notice,
        oidc_authority=f"{settings.keycloak_public_url.rstrip('/')}/realms/{settings.keycloak_realm}",
        oidc_realm=settings.keycloak_realm,
        oidc_client_id=settings.keycloak_spa_client_id,
    )


@router.get("/me", response_model=CurrentUserResponse)
def me(user: User = Depends(get_current_user)) -> CurrentUserResponse:
    return CurrentUserResponse(
        id=user.id,
        keycloak_sub=user.keycloak_sub,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_enabled=user.is_enabled,
    )
