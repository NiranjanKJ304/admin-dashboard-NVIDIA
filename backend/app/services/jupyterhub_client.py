from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class JupyterHubError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class JupyterHubServerState:
    exists: bool
    ready: bool
    pending: str | None = None


class JupyterHubClientInterface(Protocol):
    def start_server(self, username: str) -> str: ...

    def stop_server(self, username: str) -> bool: ...

    def get_server_state(self, username: str) -> JupyterHubServerState: ...

    def list_active_servers(self) -> list[str]: ...


class JupyterHubClient:
    def __init__(self, settings: Settings):
        self.base_url = settings.jupyterhub_internal_url.rstrip("/")
        self.token = settings.jupyterhub_service_api_token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def _ensure_user(self, client: httpx.Client, username: str) -> None:
        user_url = f"{self.base_url}/hub/api/users/{username}"
        resp = client.get(user_url, headers=self._headers())
        if resp.status_code == 404:
            create_resp = client.post(user_url, headers=self._headers())
            if create_resp.status_code >= 400 and create_resp.status_code != 409:
                raise JupyterHubError(
                    f"Unable to register user '{username}' in JupyterHub ({create_resp.status_code}): {create_resp.text}"
                )
        elif resp.status_code >= 400:
            raise JupyterHubError(
                f"Failed to query JupyterHub user '{username}' ({resp.status_code}): {resp.text}"
            )

    def start_server(self, username: str) -> str:
        """Requests JupyterHub to start the user's server. Returns 'running' or 'starting'."""
        with httpx.Client(timeout=30.0) as client:
            self._ensure_user(client, username)
            resp = client.post(
                f"{self.base_url}/hub/api/users/{username}/server",
                headers=self._headers(),
                json={},
            )
            if resp.status_code == 201:
                return "running"
            if resp.status_code == 202:
                return "starting"
            if resp.status_code == 400 and "already running" in resp.text.lower():
                return "running"
            raise JupyterHubError(
                f"JupyterHub refused workspace launch ({resp.status_code}): {resp.text}",
                status_code=502 if resp.status_code >= 500 else resp.status_code,
            )

    def stop_server(self, username: str) -> bool:
        """Stops the user's server. Returns True if already stopped/removed (204/404), False if still stopping (202)."""
        with httpx.Client(timeout=30.0) as client:
            resp = client.delete(
                f"{self.base_url}/hub/api/users/{username}/server",
                headers=self._headers(),
            )
            if resp.status_code in (204, 404):
                return True
            if resp.status_code == 202:
                return False
            if resp.status_code == 400 and "not running" in resp.text.lower():
                return True
            raise JupyterHubError(
                f"JupyterHub failed to stop workspace ({resp.status_code}): {resp.text}",
                status_code=502,
            )

    def get_server_state(self, username: str) -> JupyterHubServerState:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(
                f"{self.base_url}/hub/api/users/{username}",
                headers=self._headers(),
            )
            if resp.status_code == 404:
                return JupyterHubServerState(exists=False, ready=False, pending=None)
            if resp.status_code >= 400:
                raise JupyterHubError(
                    f"JupyterHub status check failed ({resp.status_code}): {resp.text}"
                )
            data = resp.json()
            servers = data.get("servers") or {}
            default_srv = servers.get("")
            if not default_srv:
                return JupyterHubServerState(exists=False, ready=False, pending=None)
            return JupyterHubServerState(
                exists=True,
                ready=bool(default_srv.get("ready")),
                pending=default_srv.get("pending"),
            )

    def list_active_servers(self) -> list[str]:
        """Return usernames that currently have an active or pending server in JupyterHub."""
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(f"{self.base_url}/hub/api/users", headers=self._headers())
            if resp.status_code >= 400:
                raise JupyterHubError(
                    f"JupyterHub user listing failed ({resp.status_code}): {resp.text}"
                )
            active_users: list[str] = []
            for user_obj in resp.json():
                servers = user_obj.get("servers") or {}
                if "" in servers:
                    active_users.append(user_obj["name"])
            return active_users
