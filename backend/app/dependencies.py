from __future__ import annotations

from fastapi import Depends

from app.config import Settings, get_settings
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubClient, JupyterHubClientInterface
from app.services.keycloak_admin import KeycloakAdminClient, KeycloakAdminInterface


def get_gpu_discovery_service(settings: Settings = Depends(get_settings)) -> GPUDiscoveryService:
    return GPUDiscoveryService(settings)


def get_keycloak_admin(settings: Settings = Depends(get_settings)) -> KeycloakAdminInterface:
    return KeycloakAdminClient(settings)


def get_jupyterhub_client(settings: Settings = Depends(get_settings)) -> JupyterHubClientInterface:
    return JupyterHubClient(settings)
