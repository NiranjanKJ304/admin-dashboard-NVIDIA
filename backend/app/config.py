from __future__ import annotations

import socket
from enum import Enum
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GPUMode(str, Enum):
    SIMULATED = "SIMULATED"
    SPARK = "SPARK"
    B200_MIG = "B200_MIG"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(
        default="postgresql+psycopg://campus_pg_admin:CHANGE_ME_POSTGRES_PASSWORD@localhost:5432/campus_gpu_lab"
    )
    gpu_mode: GPUMode = Field(default=GPUMode.SIMULATED)
    lab_host_label: str = Field(default="")

    public_base_url: str = Field(default="http://localhost:8080")

    keycloak_internal_url: str = Field(default="http://keycloak:8080/auth")
    keycloak_public_url: str = Field(default="http://localhost:8080/auth")
    keycloak_realm: str = Field(default="campus-gpu-lab")
    keycloak_spa_client_id: str = Field(default="campus-web")
    keycloak_backend_client_id: str = Field(default="campus-backend")
    keycloak_backend_client_secret: str = Field(default="CHANGE_ME_BACKEND_OIDC_SECRET")

    jupyterhub_internal_url: str = Field(default="http://jupyterhub:8000")
    jupyterhub_service_api_token: str = Field(default="CHANGE_ME_64_HEX_JH_API_TOKEN")
    internal_launcher_secret: str = Field(default="CHANGE_ME_64_HEX_LAUNCHER_SECRET")

    simulated_workspace_image: str = Field(default="campus-gpu-lab/workspace-cpu:latest")
    spark_workspace_image: str = Field(default="campus-gpu-lab/workspace-spark:latest")
    b200_workspace_image: str = Field(default="campus-gpu-lab/workspace-b200:latest")

    reconcile_interval_seconds: int = Field(default=15)
    session_startup_timeout_seconds: int = Field(default=120)
    default_assignment_hours: int = Field(default=4)
    enable_background_reconciler: bool = Field(default=True)

    @property
    def resolved_host_label(self) -> str:
        if self.lab_host_label.strip():
            return self.lab_host_label.strip()
        return socket.gethostname()

    @property
    def workspace_image_for_mode(self) -> str:
        if self.gpu_mode == GPUMode.SPARK:
            return self.spark_workspace_image
        if self.gpu_mode == GPUMode.B200_MIG:
            return self.b200_workspace_image
        return self.simulated_workspace_image

    @property
    def mode_display_label(self) -> str:
        if self.gpu_mode == GPUMode.SPARK:
            return "DGX Spark"
        if self.gpu_mode == GPUMode.B200_MIG:
            return "B200 MIG"
        return "Simulation"


@lru_cache
def get_settings() -> Settings:
    return Settings()
