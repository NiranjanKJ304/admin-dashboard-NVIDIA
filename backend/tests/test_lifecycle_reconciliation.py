from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.models import Assignment, GPUDevice, User, WorkspaceSession
from app.services.allocation import reconcile_state
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubServerState


def test_expiry_and_orphan_reconciliation_on_restart(test_env):
    db = test_env["db"]
    settings = test_env["settings"]
    discovery = GPUDiscoveryService(settings)
    jh = test_env["jh"]

    discovery.sync_inventory(db)
    db.commit()

    # Create student with an assignment that has just expired while session was running
    alice = User(
        keycloak_sub=str(uuid.uuid4()),
        username="alice",
        email="alice@campus.edu",
        full_name="Alice",
        role="student",
        is_enabled=True,
        must_change_password=False,
    )
    db.add(alice)
    db.flush()

    expired_assign = Assignment(
        student_id=alice.id,
        mode="SIMULATED",
        profile_name="1g.23gb",
        status="active",
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db.add(expired_assign)
    db.flush()

    dev1, dev2 = db.scalars(
        select(GPUDevice).where(GPUDevice.profile_name == "1g.23gb").order_by(GPUDevice.device_uuid)
    ).all()
    dev1.status = "in_use"
    dev2.status = "reserved"  # orphaned reservation with no session

    sess = WorkspaceSession(
        student_id=alice.id,
        assignment_id=expired_assign.id,
        device_id=dev1.id,
        exclusive_group_key=dev1.device_uuid,
        mode="SIMULATED",
        status="running",
        volume_name="campus-gpu-vol-alice",
    )
    db.add(sess)
    db.commit()

    # Pretend Hub has Alice's server AND an orphan server for 'ghost'
    jh.state.servers["alice"] = JupyterHubServerState(exists=True, ready=True)
    jh.state.servers["ghost"] = JupyterHubServerState(exists=True, ready=True)

    stats = reconcile_state(
        db, settings=settings, discovery_service=discovery, jupyterhub_client=jh
    )

    assert stats["expired_assignments"] == 1
    assert stats["orphan_servers_stopped"] == 1
    assert stats["released_devices"] == 1

    db.expire_all()
    refreshed_assign = db.scalar(select(Assignment).where(Assignment.id == expired_assign.id))
    refreshed_sess = db.scalar(select(WorkspaceSession).where(WorkspaceSession.id == sess.id))
    refreshed_dev1 = db.scalar(select(GPUDevice).where(GPUDevice.id == dev1.id))
    refreshed_dev2 = db.scalar(select(GPUDevice).where(GPUDevice.id == dev2.id))

    assert refreshed_assign.status == "expired"
    assert refreshed_sess.status == "expired"
    assert refreshed_dev1.status == "available"
    assert refreshed_dev2.status == "available"
    assert "ghost" in jh.stopped_users


def test_start_vs_revoke_race_prevents_resurrecting_revoked_session(test_env):
    client = test_env["client"]
    secret = test_env["settings"].internal_launcher_secret

    # Create student & assign
    st = client.post(
        "/api/admin/students",
        headers={"Authorization": "Bearer token-admin"},
        json={
            "username": "carol",
            "full_name": "Carol",
            "temporary_password": "TempPass#123",
        },
    ).json()
    asg = client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": st["id"], "profile_name": "2g.45gb", "duration_hours": 2},
    ).json()

    # Spawner authorizes launch (session enters 'starting')
    auth_resp = client.post(
        "/api/internal/spawner/authorize",
        headers={"X-Launcher-Secret": secret},
        json={"username": "carol"},
    )
    assert auth_resp.status_code == 200
    session_id = auth_resp.json()["session_id"]

    # Keep stop slow so session stays 'stopping' when mark-running arrives
    test_env["jh"].state.stop_returns_immediately = False
    rev = client.post(
        f"/api/admin/assignments/{asg['id']}/revoke",
        headers={"Authorization": "Bearer token-admin"},
    )
    assert rev.status_code == 200

    # Spawner finishes starting container and calls mark-running -> must get should_stop=True!
    mark = client.post(
        "/api/internal/spawner/mark-running",
        headers={"X-Launcher-Secret": secret},
        json={"session_id": session_id, "container_id": "cid-carol"},
    )
    assert mark.status_code == 200
    assert mark.json()["should_stop"] is True
