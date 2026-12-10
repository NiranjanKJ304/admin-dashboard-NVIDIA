from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from app.config import GPUMode, Settings
from app.database import get_session_factory
from app.models import Assignment, User, WorkspaceSession
from app.services.allocation import (
    AllocationError,
    finalize_session_stopped,
    initiate_session_stop,
    reserve_session_for_student,
)
from app.services.gpu_discovery import GPUDiscoveryService
from tests.conftest import FakeHubState, FakeJupyterHubClient, FakeNvidiaSmiRunner


def _seed_student(db, username: str) -> User:
    u = User(
        keycloak_sub=str(uuid.uuid4()),
        username=username,
        email=f"{username}@campus.edu",
        full_name=f"{username.title()} Student",
        role="student",
        is_enabled=True,
        must_change_password=False,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _assign(db, student: User, mode: str, profile: str) -> Assignment:
    a = Assignment(
        student_id=student.id,
        mode=mode,
        profile_name=profile,
        status="active",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    db.add(a)
    db.commit()
    db.refresh(a)
    return a


def test_concurrent_launch_for_last_device_prevents_double_allocation(db_session, migrated_db):
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.SIMULATED, lab_host_label="sim-race")
    discovery = GPUDiscoveryService(settings)
    discovery.sync_inventory(db_session)
    db_session.commit()

    alice = _seed_student(db_session, "alice")
    bob = _seed_student(db_session, "bob")
    # There is only ONE simulated 2g.45gb device -> both compete for the last device
    _assign(db_session, alice, GPUMode.SIMULATED.value, "2g.45gb")
    _assign(db_session, bob, GPUMode.SIMULATED.value, "2g.45gb")

    factory = get_session_factory()
    barrier = threading.Barrier(2)

    def attempt(student_id: uuid.UUID):
        with factory() as s:
            barrier.wait(timeout=5)
            try:
                sess, dev, _, _ = reserve_session_for_student(
                    s,
                    settings=settings,
                    discovery_service=discovery,
                    student_id=student_id,
                    sync_hardware=False,
                )
                return ("ok", str(sess.id), dev.device_uuid)
            except AllocationError as exc:
                return ("err", exc.error_code, exc.message)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt, alice.id)
        f2 = pool.submit(attempt, bob.id)
        r1, r2 = f1.result(), f2.result()

    outcomes = [r1[0], r2[0]]
    assert outcomes.count("ok") == 1
    assert outcomes.count("err") == 1
    err_res = r1 if r1[0] == "err" else r2
    assert err_res[1] == "GPU_BUSY"


def test_repeat_concurrent_clicks_same_student_are_idempotent(db_session, migrated_db):
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.SIMULATED, lab_host_label="sim-idem")
    discovery = GPUDiscoveryService(settings)
    discovery.sync_inventory(db_session)
    db_session.commit()

    alice = _seed_student(db_session, "alice")
    _assign(db_session, alice, GPUMode.SIMULATED.value, "1g.23gb")

    factory = get_session_factory()
    barrier = threading.Barrier(2)

    def attempt():
        with factory() as s:
            barrier.wait(timeout=5)
            sess, dev, _, _ = reserve_session_for_student(
                s,
                settings=settings,
                discovery_service=discovery,
                student_id=alice.id,
                sync_hardware=False,
            )
            return (str(sess.id), dev.device_uuid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(attempt)
        f2 = pool.submit(attempt)
        id1, uuid1 = f1.result()
        id2, uuid2 = f2.result()

    assert id1 == id2
    assert uuid1 == uuid2


def test_spark_single_gpu_exclusivity_and_reassignment_after_stop(db_session, migrated_db):
    runner = FakeNvidiaSmiRunner(
        list_output="GPU 0: NVIDIA GB10 (UUID: GPU-spark-1111)\n",
        query_csv="0, NVIDIA GB10, GPU-spark-1111, [N/A]\n",
    )
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.SPARK, lab_host_label="dgx-spark")
    discovery = GPUDiscoveryService(settings, runner)
    discovery.sync_inventory(db_session)
    db_session.commit()

    alice = _seed_student(db_session, "alice")
    bob = _seed_student(db_session, "bob")
    _assign(db_session, alice, GPUMode.SPARK.value, "Full Spark GPU")
    _assign(db_session, bob, GPUMode.SPARK.value, "Full Spark GPU")

    sess_a, dev_a, _, _ = reserve_session_for_student(
        db_session, settings=settings, discovery_service=discovery, student_id=alice.id
    )
    assert dev_a.device_uuid == "GPU-spark-1111"

    with pytest.raises(AllocationError) as exc_info:
        reserve_session_for_student(
            db_session, settings=settings, discovery_service=discovery, student_id=bob.id
        )
    assert exc_info.value.error_code == "GPU_BUSY"

    # Stopping while container is still shutting down keeps device reserved!
    jh = FakeJupyterHubClient(FakeHubState(stop_returns_immediately=False))
    stopping = initiate_session_stop(
        db_session, jupyterhub_client=jh, session_id=sess_a.id, reason="admin_stopped"
    )
    assert stopping.status == "stopping"

    with pytest.raises(AllocationError) as exc_info_2:
        reserve_session_for_student(
            db_session, settings=settings, discovery_service=discovery, student_id=bob.id
        )
    assert exc_info_2.value.error_code == "GPU_BUSY"

    # Once container stop finishes, Bob can immediately launch on Spark!
    finalize_session_stopped(db_session, sess_a.id)
    sess_b, dev_b, _, _ = reserve_session_for_student(
        db_session, settings=settings, discovery_service=discovery, student_id=bob.id
    )
    assert dev_b.device_uuid == "GPU-spark-1111"
    assert sess_b.student_id == bob.id


def test_b200_mig_concurrent_launches_get_distinct_uuids_and_missing_blocks(db_session, migrated_db):
    runner = FakeNvidiaSmiRunner(
        list_output=(
            "GPU 0: NVIDIA B200 (UUID: GPU-b200-0000)\n"
            "  MIG 1g.23gb     Device 0: (UUID: MIG-1g-0001)\n"
            "  MIG 1g.23gb     Device 1: (UUID: MIG-1g-0002)\n"
            "  MIG 2g.45gb     Device 2: (UUID: MIG-2g-0003)\n"
        )
    )
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.B200_MIG, lab_host_label="b200-node")
    discovery = GPUDiscoveryService(settings, runner)
    discovery.sync_inventory(db_session)
    db_session.commit()

    alice = _seed_student(db_session, "alice")
    bob = _seed_student(db_session, "bob")
    carol = _seed_student(db_session, "carol")

    _assign(db_session, alice, GPUMode.B200_MIG.value, "1g.23gb")
    _assign(db_session, bob, GPUMode.B200_MIG.value, "1g.23gb")
    _assign(db_session, carol, GPUMode.B200_MIG.value, "2g.45gb")

    _, dev_a, _, _ = reserve_session_for_student(
        db_session, settings=settings, discovery_service=discovery, student_id=alice.id
    )
    _, dev_b, _, _ = reserve_session_for_student(
        db_session, settings=settings, discovery_service=discovery, student_id=bob.id
    )
    assert dev_a.device_uuid != dev_b.device_uuid
    assert {dev_a.device_uuid, dev_b.device_uuid} == {"MIG-1g-0001", "MIG-1g-0002"}

    # Remove the 2g.45gb MIG instance from host -> Carol's launch must block with DEVICE_OFFLINE
    runner.list_output = (
        "GPU 0: NVIDIA B200 (UUID: GPU-b200-0000)\n"
        "  MIG 1g.23gb     Device 0: (UUID: MIG-1g-0001)\n"
        "  MIG 1g.23gb     Device 1: (UUID: MIG-1g-0002)\n"
    )
    with pytest.raises(AllocationError) as exc_info:
        reserve_session_for_student(
            db_session, settings=settings, discovery_service=discovery, student_id=carol.id
        )
    assert exc_info.value.error_code == "DEVICE_OFFLINE"
