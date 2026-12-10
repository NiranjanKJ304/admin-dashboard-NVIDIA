from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from pathlib import Path

import pytest

from app.auth import VerifiedToken


def _register_student_and_token(test_env, username: str, temp_pw: str = "TempPass#123"):
    client = test_env["client"]
    resp = client.post(
        "/api/admin/students",
        headers={"Authorization": "Bearer token-admin"},
        json={
            "username": username,
            "full_name": f"{username.title()} User",
            "email": f"{username}@campus.edu",
            "temporary_password": temp_pw,
        },
    )
    assert resp.status_code == 201, resp.text
    student = resp.json()
    token = f"token-{username}"
    test_env["verifier"].register(
        token,
        VerifiedToken(
            sub=student["keycloak_sub"],
            username=username,
            email=student["email"],
            full_name=student["full_name"],
            roles={"student"},
        ),
    )
    return student, token


def test_role_enforcement_and_cross_student_isolation(test_env):
    client = test_env["client"]
    alice, tok_alice = _register_student_and_token(test_env, "alice")
    bob, tok_bob = _register_student_and_token(test_env, "bob")

    # Student cannot hit admin API
    assert client.get("/api/admin/students", headers={"Authorization": f"Bearer {tok_alice}"}).status_code == 403
    assert client.get("/api/admin/inventory", headers={"Authorization": f"Bearer {tok_alice}"}).status_code == 403

    # Admin cannot hit student API
    assert client.get("/api/student/dashboard", headers={"Authorization": "Bearer token-admin"}).status_code == 403

    # Assign Bob a GPU and launch Bob
    asg = client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": bob["id"], "profile_name": "1g.23gb", "duration_hours": 2},
    )
    assert asg.status_code == 201
    bob_assignment_id = asg.json()["id"]

    launch_bob = client.post(
        "/api/student/sessions/launch",
        headers={"Authorization": f"Bearer {tok_bob}"},
    )
    assert launch_bob.status_code == 200
    bob_session_id = launch_bob.json()["session"]["id"]

    # Alice is denied access to Bob's assignment and session records
    assert (
        client.get(
            f"/api/student/assignments/{bob_assignment_id}",
            headers={"Authorization": f"Bearer {tok_alice}"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/student/sessions/{bob_session_id}",
            headers={"Authorization": f"Bearer {tok_alice}"},
        ).status_code
        == 403
    )


def test_direct_jupyterhub_spawn_authorization_blocks_unassigned_and_bad_secret(test_env):
    client = test_env["client"]
    alice, _ = _register_student_and_token(test_env, "alice")
    secret = test_env["settings"].internal_launcher_secret

    # Bad or missing secret rejected
    assert client.post("/api/internal/spawner/authorize", json={"username": "alice"}).status_code == 403
    assert (
        client.post(
            "/api/internal/spawner/authorize",
            headers={"X-Launcher-Secret": "wrong-secret"},
            json={"username": "alice"},
        ).status_code
        == 403
    )

    # Unassigned student direct JupyterHub spawn blocked
    deny = client.post(
        "/api/internal/spawner/authorize",
        headers={"X-Launcher-Secret": secret},
        json={"username": "alice"},
    )
    assert deny.status_code == 403
    assert deny.json()["detail"]["error_code"] == "NO_ASSIGNMENT"

    # Assign 1g.23gb to Alice; direct spawn succeeds with server-determined spec ONLY
    client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": alice["id"], "profile_name": "1g.23gb", "duration_hours": 2},
    )
    allow = client.post(
        "/api/internal/spawner/authorize",
        headers={"X-Launcher-Secret": secret},
        json={
            "username": "alice",
            # Attempted spoofing must be ignored cleanly
            "device_uuid": "GPU-SPOOFED",
            "image": "evil/root-image:latest",
        },
    )
    assert allow.status_code == 200
    spec = allow.json()
    assert spec["profile_name"] == "1g.23gb"
    assert spec["device_uuid"].startswith("SIM-B200-0-1G23GB-")
    assert spec["image"] == test_env["settings"].simulated_workspace_image
    assert spec["attach_gpu"] is False


def test_disabled_account_stops_session_and_blocks_login_and_launch(test_env):
    client = test_env["client"]
    alice, tok_alice = _register_student_and_token(test_env, "alice")
    assert alice["must_change_password"] is True

    # Student signs in first time -> must_change_password flips false
    me = client.get("/api/me", headers={"Authorization": f"Bearer {tok_alice}"})
    assert me.status_code == 200

    client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": alice["id"], "profile_name": "1g.23gb", "duration_hours": 2},
    )
    launch = client.post(
        "/api/student/sessions/launch",
        headers={"Authorization": f"Bearer {tok_alice}"},
    )
    assert launch.status_code == 200
    assert "alice" in test_env["jh"].started_users

    # Disable Alice -> Keycloak logout + Hub stop + future API access blocked
    dis = client.post(
        f"/api/admin/students/{alice['id']}/disable",
        headers={"Authorization": "Bearer token-admin"},
    )
    assert dis.status_code == 200
    assert dis.json()["is_enabled"] is False
    assert "alice" in test_env["jh"].stopped_users
    assert test_env["kc"].users_by_sub[alice["keycloak_sub"]].logged_out_count == 1

    assert (
        client.get("/api/student/dashboard", headers={"Authorization": f"Bearer {tok_alice}"}).status_code
        == 403
    )


def test_campus_spawner_container_security_and_device_request_isolation(monkeypatch):
    """Verify CampusGPULabSpawner enforces non-root, no docker sock, and DeviceRequest UUID attachment."""
    jh_dir = Path(__file__).resolve().parent.parent.parent / "jupyterhub"
    spawner_path = jh_dir / "campus_spawner.py"

    # Provide lightweight stub for dockerspawner + docker.types so this runs without docker daemon/hub image
    import types

    fake_docker_mod = types.ModuleType("docker")
    fake_docker_types = types.ModuleType("docker.types")

    class FakeDeviceRequest:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    fake_docker_types.DeviceRequest = FakeDeviceRequest
    fake_docker_mod.types = fake_docker_types

    fake_ds_mod = types.ModuleType("dockerspawner")

    class StubDockerSpawner:
        def __init__(self):
            self.user = types.SimpleNamespace(name="alice")
            self.user.get_auth_state = self._get_auth_state
            self.user_options = {"device_uuid": "SPOOF", "privileged": True}
            self.environment = {}
            self.extra_host_config = {}
            self.extra_create_kwargs = {}
            self.volumes = {}
            self.container_id = "cid-123"
            self.container_name = "campus-gpu-alice"
            self.log = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None)

        async def _get_auth_state(self):
            return {"oauth_user": {"sub": "sub-alice"}}

        def get_state(self):
            return {}

        def load_state(self, state):
            pass

        def clear_state(self):
            pass

        async def start(self):
            return ("172.18.0.5", 8888)

        async def stop(self, now=False):
            return None

    fake_ds_mod.DockerSpawner = StubDockerSpawner

    fake_tornado = types.ModuleType("tornado")
    fake_tornado_web = types.ModuleType("tornado.web")

    class FakeHTTPError(Exception):
        def __init__(self, status_code, log_message="", reason=""):
            super().__init__(reason or log_message)
            self.status_code = status_code

    fake_tornado_web.HTTPError = FakeHTTPError
    fake_tornado.web = fake_tornado_web

    monkeypatch.setitem(sys.modules, "docker", fake_docker_mod)
    monkeypatch.setitem(sys.modules, "docker.types", fake_docker_types)
    monkeypatch.setitem(sys.modules, "dockerspawner", fake_ds_mod)
    monkeypatch.setitem(sys.modules, "tornado", fake_tornado)
    monkeypatch.setitem(sys.modules, "tornado.web", fake_tornado_web)
    monkeypatch.setenv("BACKEND_INTERNAL_URL", "http://backend:8000")
    monkeypatch.setenv("INTERNAL_LAUNCHER_SECRET", "sec")

    spec = importlib.util.spec_from_file_location("campus_spawner_testmod", spawner_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    spawner = mod.CampusGPULabSpawner()

    async def fake_post(path, payload):
        class FakeResp:
            def __init__(self, status_code, data):
                self.status_code = status_code
                self._data = data
                self.text = str(data)

            def json(self):
                return self._data

        if path.endswith("/authorize"):
            return FakeResp(
                200,
                {
                    "session_id": "sess-1",
                    "image": "campus-gpu-lab/workspace-b200:latest",
                    "volume_name": "campus-gpu-vol-1234",
                    "device_uuid": "MIG-test-uuid-0001",
                    "attach_gpu": True,
                    "gpu_mode": "B200_MIG",
                    "profile_name": "1g.23gb",
                },
            )
        return FakeResp(200, {"status": "running", "should_stop": False})

    spawner._post_internal = fake_post
    asyncio.run(spawner.start())

    assert spawner.user_options == {}
    assert spawner.extra_create_kwargs["user"] == "1000:100"
    assert spawner.extra_host_config["privileged"] is False
    assert spawner.extra_host_config["cap_drop"] == ["ALL"]
    assert spawner.extra_host_config["security_opt"] == ["no-new-privileges:true"]
    assert "/var/run/docker.sock" not in spawner.volumes
    assert list(spawner.volumes.keys()) == ["campus-gpu-vol-1234"]
    dev_reqs = spawner.extra_host_config["device_requests"]
    assert len(dev_reqs) == 1
    assert dev_reqs[0].kwargs["device_ids"] == ["MIG-test-uuid-0001"]
    assert dev_reqs[0].kwargs["capabilities"] == [["gpu", "compute", "utility"]]
