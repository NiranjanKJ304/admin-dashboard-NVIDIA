from __future__ import annotations

from app.auth import VerifiedToken


def test_full_admin_and_two_student_lifecycle(test_env):
    client = test_env["client"]

    # 1. System info confirms Simulation mode
    info = client.get("/api/system/info").json()
    assert info["gpu_mode"] == "SIMULATED"
    assert info["mode_label"] == "Simulation"
    assert info["is_simulation"] is True

    # 2. Admin creates two students (alice, bob)
    alice = client.post(
        "/api/admin/students",
        headers={"Authorization": "Bearer token-admin"},
        json={"username": "alice", "full_name": "Alice Student", "temporary_password": "TempPass#123"},
    ).json()
    bob = client.post(
        "/api/admin/students",
        headers={"Authorization": "Bearer token-admin"},
        json={"username": "bob", "full_name": "Bob Student", "temporary_password": "TempPass#123"},
    ).json()

    test_env["verifier"].register(
        "tok-alice",
        VerifiedToken(sub=alice["keycloak_sub"], username="alice", email=None, full_name="Alice Student", roles={"student"}),
    )
    test_env["verifier"].register(
        "tok-bob",
        VerifiedToken(sub=bob["keycloak_sub"], username="bob", email=None, full_name="Bob Student", roles={"student"}),
    )

    # 3. Assign the single 2g.45gb simulated slice to both Alice and Bob
    a_alice = client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": alice["id"], "profile_name": "2g.45gb", "duration_hours": 4},
    )
    assert a_alice.status_code == 201
    a_bob = client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": bob["id"], "profile_name": "2g.45gb", "duration_hours": 4},
    )
    assert a_bob.status_code == 201

    # 4. Alice launches successfully -> gets persistent volume name
    launch_a = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-alice"})
    assert launch_a.status_code == 200
    sess_a = launch_a.json()["session"]
    vol_a = sess_a["volume_name"]
    assert sess_a["status"] == "running"
    assert launch_a.json()["workspace_url"] == "/user/alice/lab"

    # Repeat click by Alice returns same session idempotently
    launch_a_repeat = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-alice"})
    assert launch_a_repeat.status_code == 200
    assert launch_a_repeat.json()["session"]["id"] == sess_a["id"]

    # 5. Bob sees GPU busy on dashboard and launch returns 409 GPU_BUSY
    dash_b = client.get("/api/student/dashboard", headers={"Authorization": "Bearer tok-bob"}).json()
    assert dash_b["availability_status"] == "busy"
    assert dash_b["can_launch"] is False
    launch_b = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-bob"})
    assert launch_b.status_code == 409
    assert launch_b.json()["detail"]["error_code"] == "GPU_BUSY"

    # 6. Admin stops Alice's session -> Alice retains assignment & can relaunch with SAME persistent volume
    stop_a = client.post(
        f"/api/admin/sessions/{sess_a['id']}/stop",
        headers={"Authorization": "Bearer token-admin"},
    )
    assert stop_a.status_code == 200
    assert stop_a.json()["status"] == "stopped"

    relaunch_a = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-alice"})
    assert relaunch_a.status_code == 200
    assert relaunch_a.json()["session"]["volume_name"] == vol_a

    # 7. Admin revokes Alice's assignment -> stops Alice's running session & blocks relaunch
    rev_a = client.post(
        f"/api/admin/assignments/{a_alice.json()['id']}/revoke",
        headers={"Authorization": "Bearer token-admin"},
    )
    assert rev_a.status_code == 200
    assert rev_a.json()["status"] == "revoked"

    alice_blocked = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-alice"})
    assert alice_blocked.status_code == 403
    assert alice_blocked.json()["detail"]["error_code"] == "ASSIGNMENT_REVOKED"

    # 8. Now Bob can launch!
    launch_b_ok = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-bob"})
    assert launch_b_ok.status_code == 200
    assert launch_b_ok.json()["session"]["status"] == "running"

    # 9. Admin reassigns Alice a 1g.23gb slice -> Alice launches & volume persists!
    re_alice = client.post(
        "/api/admin/assignments",
        headers={"Authorization": "Bearer token-admin"},
        json={"student_id": alice["id"], "profile_name": "1g.23gb", "duration_hours": 4},
    )
    assert re_alice.status_code == 201
    launch_a_new = client.post("/api/student/sessions/launch", headers={"Authorization": "Bearer tok-alice"})
    assert launch_a_new.status_code == 200
    assert launch_a_new.json()["session"]["volume_name"] == vol_a

    # 10. Audit log contains all admin and session actions
    logs = client.get("/api/admin/audit-logs", headers={"Authorization": "Bearer token-admin"}).json()
    actions = {entry["action"] for entry in logs}
    assert {"student_created", "gpu_assigned", "session_launched", "session_stopped", "assignment_revoked"} <= actions
