from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class KeycloakAdminError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class KeycloakUserRecord:
    keycloak_sub: str
    username: str
    email: str | None
    full_name: str
    role: str
    is_enabled: bool
    must_change_password: bool


class KeycloakAdminInterface(Protocol):
    def create_user(
        self,
        *,
        username: str,
        full_name: str,
        email: str | None,
        password: str,
        role: str,
        temporary_password: bool,
    ) -> KeycloakUserRecord: ...

    def set_user_enabled(self, *, keycloak_sub: str, enabled: bool) -> None: ...

    def logout_user(self, *, keycloak_sub: str) -> None: ...


class KeycloakAdminClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = settings.keycloak_internal_url.rstrip("/")
        self.realm = settings.keycloak_realm

    def _get_service_token(self) -> str:
        token_url = f"{self.base_url}/realms/{self.realm}/protocol/openid-connect/token"
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self.settings.keycloak_backend_client_id,
                        "client_secret": self.settings.keycloak_backend_client_secret,
                    },
                )
        except httpx.HTTPError as exc:
            raise KeycloakAdminError(f"Unable to reach Keycloak token endpoint: {exc}") from exc

        if resp.status_code >= 400:
            raise KeycloakAdminError(
                f"Keycloak service authentication failed ({resp.status_code}): {resp.text}",
                status_code=502,
            )
        return resp.json()["access_token"]

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._get_service_token()}"}

    @staticmethod
    def _split_name(full_name: str) -> tuple[str, str]:
        parts = [p for p in full_name.strip().split() if p]
        if not parts:
            return ("User", "Account")
        if len(parts) == 1:
            return (parts[0], parts[0])
        return (parts[0], " ".join(parts[1:]))

    def create_user(
        self,
        *,
        username: str,
        full_name: str,
        email: str | None,
        password: str,
        role: str,
        temporary_password: bool = True,
    ) -> KeycloakUserRecord:
        headers = self._headers()
        first_name, last_name = self._split_name(full_name)
        users_url = f"{self.base_url}/admin/realms/{self.realm}/users"

        payload: dict = {
            "username": username,
            "firstName": first_name,
            "lastName": last_name,
            "enabled": True,
            "emailVerified": True,
            "requiredActions": ["UPDATE_PASSWORD"] if temporary_password else [],
        }
        if email:
            payload["email"] = email

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(users_url, headers=headers, json=payload)
            if resp.status_code == 409:
                raise KeycloakAdminError(f"User '{username}' already exists in Keycloak.", status_code=409)
            if resp.status_code >= 400:
                raise KeycloakAdminError(
                    f"Failed to create Keycloak user ({resp.status_code}): {resp.text}",
                    status_code=502,
                )

            location = resp.headers.get("Location", "")
            user_id = location.rstrip("/").split("/")[-1] if location else ""
            if not user_id:
                lookup = client.get(users_url, headers=headers, params={"username": username, "exact": "true"})
                lookup.raise_for_status()
                items = lookup.json()
                if not items:
                    raise KeycloakAdminError("Created user could not be retrieved from Keycloak.")
                user_id = items[0]["id"]

            pw_resp = client.put(
                f"{users_url}/{user_id}/reset-password",
                headers=headers,
                json={"type": "password", "value": password, "temporary": temporary_password},
            )
            if pw_resp.status_code >= 400:
                raise KeycloakAdminError(
                    f"Failed to set password in Keycloak ({pw_resp.status_code}): {pw_resp.text}",
                    status_code=502,
                )

            role_resp = client.get(
                f"{self.base_url}/admin/realms/{self.realm}/roles/{role}",
                headers=headers,
            )
            if role_resp.status_code >= 400:
                raise KeycloakAdminError(
                    f"Realm role '{role}' not found in Keycloak ({role_resp.status_code}).",
                    status_code=502,
                )
            role_obj = role_resp.json()

            map_resp = client.post(
                f"{users_url}/{user_id}/role-mappings/realm",
                headers=headers,
                json=[role_obj],
            )
            if map_resp.status_code >= 400:
                raise KeycloakAdminError(
                    f"Failed to assign role '{role}' in Keycloak ({map_resp.status_code}): {map_resp.text}",
                    status_code=502,
                )

        return KeycloakUserRecord(
            keycloak_sub=user_id,
            username=username,
            email=email,
            full_name=full_name,
            role=role,
            is_enabled=True,
            must_change_password=temporary_password,
        )

    def set_user_enabled(self, *, keycloak_sub: str, enabled: bool) -> None:
        headers = self._headers()
        user_url = f"{self.base_url}/admin/realms/{self.realm}/users/{keycloak_sub}"
        with httpx.Client(timeout=10.0) as client:
            resp = client.put(user_url, headers=headers, json={"enabled": enabled})
            if resp.status_code >= 400:
                raise KeycloakAdminError(
                    f"Failed to update user status in Keycloak ({resp.status_code}): {resp.text}",
                    status_code=502,
                )
            if not enabled:
                self.logout_user(keycloak_sub=keycloak_sub)

    def logout_user(self, *, keycloak_sub: str) -> None:
        headers = self._headers()
        logout_url = f"{self.base_url}/admin/realms/{self.realm}/users/{keycloak_sub}/logout"
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(logout_url, headers=headers)
            if resp.status_code >= 400 and resp.status_code != 404:
                logger.warning("Keycloak logout failed for %s: %s", keycloak_sub, resp.text)
