from __future__ import annotations

from app.config import GPUMode, Settings
from app.services.gpu_discovery import (
    GPUDiscoveryService,
    parse_b200_mig_devices,
    parse_mig_profile_metadata,
    parse_spark_devices,
)
from tests.conftest import FakeNvidiaSmiRunner


def test_simulated_mode_seeds_b200_profiles(db_session, migrated_db):
    settings = Settings(
        database_url=migrated_db,
        gpu_mode=GPUMode.SIMULATED,
        lab_host_label="sim-node-1",
    )
    service = GPUDiscoveryService(settings)
    devices = service.sync_inventory(db_session)
    db_session.commit()

    assert len(devices) == 3
    assert all(d.is_simulated for d in devices)
    assert all(d.host == "sim-node-1" for d in devices)
    assert {d.profile_name for d in devices} == {"1g.23gb", "2g.45gb"}
    p_1g = [d for d in devices if d.profile_name == "1g.23gb"]
    p_2g = [d for d in devices if d.profile_name == "2g.45gb"]
    assert len(p_1g) == 2
    assert p_1g[0].nominal_vram_gb == 23
    assert p_1g[0].compute_capacity == "1/7 SMs (1g)"
    assert len(p_2g) == 1
    assert p_2g[0].nominal_vram_gb == 45
    assert p_2g[0].compute_capacity == "2/7 SMs (2g)"


def test_spark_discovery_handles_unified_memory_and_offline_missing(db_session, migrated_db):
    list_output = "GPU 0: NVIDIA GB10 (UUID: GPU-spark-0000-1111-2222-333333333333)\n"
    query_csv = "0, NVIDIA GB10, GPU-spark-0000-1111-2222-333333333333, [N/A]\n"

    parsed = parse_spark_devices(list_output, query_csv, host="dgx-spark-01")
    assert len(parsed) == 1
    assert parsed[0].profile_name == "Full Spark GPU"
    assert parsed[0].device_uuid == "GPU-spark-0000-1111-2222-333333333333"
    assert parsed[0].nominal_vram_gb is None
    assert parsed[0].compute_capacity == "Full GPU (100%)"

    runner = FakeNvidiaSmiRunner(list_output=list_output, query_csv=query_csv)
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.SPARK, lab_host_label="dgx-spark-01")
    service = GPUDiscoveryService(settings, runner)
    devices = service.sync_inventory(db_session)
    db_session.commit()

    assert len(devices) == 1
    assert devices[0].status == "available"
    assert devices[0].is_present is True

    # Simulate GPU vanishing / nvidia-smi failure -> marked offline
    runner.fail = True
    devices_after = service.sync_inventory(db_session)
    db_session.commit()
    assert len(devices_after) == 1
    assert devices_after[0].is_present is False
    assert devices_after[0].status == "offline"


def test_b200_mig_discovery_and_missing_mig_detection(db_session, migrated_db):
    list_output = (
        "GPU 0: NVIDIA B200 (UUID: GPU-b200-0000-1111-2222-333333333333)\n"
        "  MIG 1g.23gb     Device 0: (UUID: MIG-aaaa0001-0000-0000-0000-000000000001)\n"
        "  MIG 1g.23gb     Device 1: (UUID: MIG-aaaa0002-0000-0000-0000-000000000002)\n"
        "  MIG 2g.45gb     Device 2: (UUID: MIG-bbbb0001-0000-0000-0000-000000000003)\n"
    )
    parsed = parse_b200_mig_devices(list_output, host="b200-prod-01")
    assert len(parsed) == 3
    assert parsed[0].device_uuid == "MIG-aaaa0001-0000-0000-0000-000000000001"
    assert parsed[0].physical_gpu_uuid == "GPU-b200-0000-1111-2222-333333333333"
    assert parsed[0].profile_name == "1g.23gb"
    assert parsed[0].nominal_vram_gb == 23
    assert parsed[2].profile_name == "2g.45gb"
    assert parsed[2].nominal_vram_gb == 45

    assert parse_mig_profile_metadata("1g.23gb+me") == (23, "1/7 SMs (1g + Media)")
    assert parse_mig_profile_metadata("3g.90gb") == (90, "3/7 SMs (3g)")

    runner = FakeNvidiaSmiRunner(list_output=list_output)
    settings = Settings(database_url=migrated_db, gpu_mode=GPUMode.B200_MIG, lab_host_label="b200-prod-01")
    service = GPUDiscoveryService(settings, runner)
    devices = service.sync_inventory(db_session)
    db_session.commit()
    assert len(devices) == 3

    # Remove the 2g.45gb MIG instance outside the app -> marked offline & missing
    runner.list_output = (
        "GPU 0: NVIDIA B200 (UUID: GPU-b200-0000-1111-2222-333333333333)\n"
        "  MIG 1g.23gb     Device 0: (UUID: MIG-aaaa0001-0000-0000-0000-000000000001)\n"
        "  MIG 1g.23gb     Device 1: (UUID: MIG-aaaa0002-0000-0000-0000-000000000002)\n"
    )
    updated = service.sync_inventory(db_session)
    db_session.commit()
    by_profile = {d.profile_name: d for d in updated if not d.is_present}
    assert "2g.45gb" in by_profile
    assert by_profile["2g.45gb"].status == "offline"
