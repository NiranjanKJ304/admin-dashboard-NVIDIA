from __future__ import annotations

import os
from typing import Any

import docker.types
import httpx
from dockerspawner import DockerSpawner
from tornado import web


class CampusGPULabSpawner(DockerSpawner):
    """
    Trusted server-side DockerSpawner that authorizes every spawn against FastAPI,
    obtains the GPU/MIG UUID and image from the database-backed reservation,
    ignores all client options, and enforces strict non-root container isolation.
    """

    def _backend_url(self) -> str:
        return os.environ["BACKEND_INTERNAL_URL"].rstrip("/")

    def _launcher_headers(self) -> dict[str, str]:
        return {"X-Launcher-Secret": os.environ["INTERNAL_LAUNCHER_SECRET"]}

    def get_state(self) -> dict[str, Any]:
        state = super().get_state()
        if getattr(self, "_active_session_id", None):
            state["campus_session_id"] = self._active_session_id
        return state

    def load_state(self, state: dict[str, Any]) -> None:
        super().load_state(state)
        self._active_session_id = state.get("campus_session_id")

    def clear_state(self) -> None:
        super().clear_state()
        self._active_session_id = None

    async def _post_internal(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=20.0) as client:
            return await client.post(
                f"{self._backend_url()}{path}",
                headers=self._launcher_headers(),
                json=payload,
            )

    async def start(self) -> tuple[str, int]:
        # Ignore any user-supplied options; students can never choose device, image, or docker args.
        self.user_options = {}

        keycloak_sub = None
        try:
            auth_state = await self.user.get_auth_state()
            if isinstance(auth_state, dict):
                oauth_user = auth_state.get("oauth_user") or {}
                keycloak_sub = oauth_user.get("sub")
        except Exception as exc:
            self.log.warning("Could not read auth_state for %s: %s", self.user.name, exc)

        resp = await self._post_internal(
            "/api/internal/spawner/authorize",
            {"username": self.user.name, "keycloak_sub": keycloak_sub},
        )
        if resp.status_code != 200:
            detail = "Workspace launch denied."
            try:
                body = resp.json()
                raw_detail = body.get("detail")
                if isinstance(raw_detail, dict):
                    detail = raw_detail.get("message") or detail
                elif isinstance(raw_detail, str):
                    detail = raw_detail
            except Exception:
                detail = resp.text or detail
            self.log.warning("Spawn denied for %s (%s): %s", self.user.name, resp.status_code, detail)
            raise web.HTTPError(403, log_message=detail, reason=detail)

        spec = resp.json()
        session_id = spec["session_id"]
        self._active_session_id = session_id

        # Configure container strictly from validated server-side spec
        self.image = spec["image"]
        self.remove = True
        self.notebook_dir = "/home/jovyan/work"
        self.volumes = {
            spec["volume_name"]: {
                "bind": "/home/jovyan/work",
                "mode": "rw",
            }
        }

        self.extra_create_kwargs = {
            "user": "1000:100",
            "labels": {
                "campus.managed": "true",
                "campus.session_id": str(session_id),
                "campus.username": self.user.name,
                "campus.device_uuid": spec["device_uuid"],
                "campus.gpu_mode": spec["gpu_mode"],
            },
        }

        host_config: dict[str, Any] = {
            "privileged": False,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
        }

        self.environment = dict(self.environment or {})
        self.environment["CAMPUS_GPU_MODE"] = spec["gpu_mode"]
        self.environment["CAMPUS_PROFILE_NAME"] = spec["profile_name"]
        self.environment["GRANT_SUDO"] = "no"

        if spec["attach_gpu"]:
            device_uuid = spec["device_uuid"]
            host_config["device_requests"] = [
                docker.types.DeviceRequest(
                    device_ids=[device_uuid],
                    capabilities=[["gpu", "compute", "utility"]],
                )
            ]
            self.environment["NVIDIA_VISIBLE_DEVICES"] = device_uuid
            self.environment["NVIDIA_DRIVER_CAPABILITIES"] = "compute,utility"
        else:
            self.environment["NVIDIA_VISIBLE_DEVICES"] = "void"
            self.environment["CUDA_VISIBLE_DEVICES"] = ""

        self.extra_host_config = host_config

        try:
            ip, port = await super().start()
        except Exception as exc:
            self.log.error("Container launch failed for %s: %s", self.user.name, exc)
            try:
                await super().stop(now=True)
            except Exception:
                pass
            try:
                await self._post_internal(
                    "/api/internal/spawner/mark-failed",
                    {"session_id": session_id, "error_message": str(exc)[:1800]},
                )
            except Exception as cb_exc:
                self.log.error("Failed to report launch failure to backend: %s", cb_exc)
            raise

        mark_resp = await self._post_internal(
            "/api/internal/spawner/mark-running",
            {
                "session_id": session_id,
                "container_id": getattr(self, "container_id", None),
                "container_name": getattr(self, "container_name", None),
                "workspace_url": f"/user/{self.user.name}/lab",
            },
        )
        if mark_resp.status_code == 200 and mark_resp.json().get("should_stop"):
            self.log.warning("Session %s was revoked/stopped during startup; tearing down.", session_id)
            await super().stop(now=True)
            await self._post_internal(
                "/api/internal/spawner/mark-stopped",
                {"session_id": session_id},
            )
            raise web.HTTPError(
                403,
                log_message="Session stopped or revoked during launch.",
                reason="Session stopped or revoked during launch.",
            )

        return ip, port

    async def stop(self, now: bool = False) -> None:
        session_id = getattr(self, "_active_session_id", None)
        try:
            await super().stop(now=now)
        finally:
            if session_id:
                try:
                    await self._post_internal(
                        "/api/internal/spawner/mark-stopped",
                        {"session_id": session_id},
                    )
                except Exception as exc:
                    self.log.warning("Failed to notify backend of stop for %s: %s", session_id, exc)
