from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import GPUMode, Settings
from app.models import ACTIVE_SESSION_STATUSES, GPUDevice, WorkspaceSession

logger = logging.getLogger(__name__)

# Known NVIDIA B200 MIG profiles -> (nominal_vram_gb, compute_capacity)
B200_MIG_PROFILE_SPECS: dict[str, tuple[int, str]] = {
    "1g.23gb": (23, "1/7 SMs (1g)"),
    "1g.23gb+me": (23, "1/7 SMs (1g + Media)"),
    "1g.45gb": (45, "1/7 SMs (1g)"),
    "2g.45gb": (45, "2/7 SMs (2g)"),
    "3g.90gb": (90, "3/7 SMs (3g)"),
    "4g.90gb": (90, "4/7 SMs (4g)"),
    "7g.180gb": (180, "7/7 SMs (Full MIG)"),
}

GPU_LINE_RE = re.compile(
    r"^GPU\s+(?P<gpu_index>\d+):\s+(?P<name>.+?)\s+\(UUID:\s*(?P<uuid>GPU-[^\s\)]+)\)\s*$"
)
MIG_LINE_RE = re.compile(
    r"^\s*MIG\s+(?P<profile>\S+)\s+Device\s+(?P<mig_index>\d+):\s+\(UUID:\s*(?P<uuid>MIG-[^\s\)]+)\)\s*$"
)
GENERIC_MIG_PROFILE_RE = re.compile(
    r"^(?:(?P<compute_c>\d+)c\.)?(?P<slices>\d+)g\.(?P<mem_gb>\d+)gb(?P<suffix>\+\S+)?$"
)


@dataclass(frozen=True)
class DiscoveredDevice:
    mode: str
    host: str
    device_type: str
    device_uuid: str
    physical_gpu_uuid: str
    gpu_index: int | None
    mig_device_index: int | None
    profile_name: str
    nominal_vram_gb: int | None
    compute_capacity: str | None
    is_simulated: bool


class NvidiaSmiRunner(Protocol):
    def run_list_gpus(self) -> str: ...

    def run_query_gpu_csv(self) -> str: ...


class SubprocessNvidiaSmiRunner:
    def _exec(self, args: list[str]) -> str:
        proc = subprocess.run(
            ["nvidia-smi", *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        return proc.stdout

    def run_list_gpus(self) -> str:
        return self._exec(["-L"])

    def run_query_gpu_csv(self) -> str:
        return self._exec(
            ["--query-gpu=index,name,uuid,memory.total", "--format=csv,noheader,nounits"]
        )


def parse_mig_profile_metadata(profile_name: str) -> tuple[int | None, str | None]:
    normalized = profile_name.strip().lower()
    if normalized in B200_MIG_PROFILE_SPECS:
        return B200_MIG_PROFILE_SPECS[normalized]
    match = GENERIC_MIG_PROFILE_RE.match(normalized)
    if not match:
        return None, None
    mem_gb = int(match.group("mem_gb"))
    slices = match.group("slices")
    suffix = match.group("suffix") or ""
    compute_c = match.group("compute_c")
    if compute_c:
        cap = f"{compute_c}c / {slices}g slices{suffix}"
    else:
        cap = f"{slices}g slice{'s' if slices != '1' else ''}{suffix}"
    return mem_gb, cap


def parse_nvidia_smi_query_csv(csv_output: str) -> dict[str, int | None]:
    """Map GPU UUID -> nominal VRAM in GB (None for unified/N/A memory)."""
    vram_by_uuid: dict[str, int | None] = {}
    for raw_line in csv_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        gpu_uuid = parts[2]
        mem_str = parts[3]
        try:
            mib = float(mem_str)
            vram_by_uuid[gpu_uuid] = max(1, round(mib / 1024.0))
        except ValueError:
            vram_by_uuid[gpu_uuid] = None
    return vram_by_uuid


def parse_spark_devices(
    list_output: str,
    query_csv_output: str | None,
    host: str,
) -> list[DiscoveredDevice]:
    vram_map = parse_nvidia_smi_query_csv(query_csv_output) if query_csv_output else {}
    devices: list[DiscoveredDevice] = []
    for raw_line in list_output.splitlines():
        match = GPU_LINE_RE.match(raw_line.strip())
        if not match:
            continue
        gpu_idx = int(match.group("gpu_index"))
        gpu_name = match.group("name").strip()
        gpu_uuid = match.group("uuid").strip()
        devices.append(
            DiscoveredDevice(
                mode=GPUMode.SPARK.value,
                host=host,
                device_type=gpu_name,
                device_uuid=gpu_uuid,
                physical_gpu_uuid=gpu_uuid,
                gpu_index=gpu_idx,
                mig_device_index=None,
                profile_name="Full Spark GPU",
                nominal_vram_gb=vram_map.get(gpu_uuid),
                compute_capacity="Full GPU (100%)",
                is_simulated=False,
            )
        )
    return devices


def parse_b200_mig_devices(list_output: str, host: str) -> list[DiscoveredDevice]:
    devices: list[DiscoveredDevice] = []
    current_gpu_idx: int | None = None
    current_gpu_name = "NVIDIA B200"
    current_gpu_uuid: str | None = None

    for raw_line in list_output.splitlines():
        gpu_match = GPU_LINE_RE.match(raw_line.strip())
        if gpu_match:
            current_gpu_idx = int(gpu_match.group("gpu_index"))
            current_gpu_name = gpu_match.group("name").strip()
            current_gpu_uuid = gpu_match.group("uuid").strip()
            continue

        mig_match = MIG_LINE_RE.match(raw_line)
        if mig_match and current_gpu_uuid is not None:
            profile_name = mig_match.group("profile").strip()
            mig_idx = int(mig_match.group("mig_index"))
            mig_uuid = mig_match.group("uuid").strip()
            nominal_vram_gb, compute_capacity = parse_mig_profile_metadata(profile_name)
            devices.append(
                DiscoveredDevice(
                    mode=GPUMode.B200_MIG.value,
                    host=host,
                    device_type=f"{current_gpu_name} MIG",
                    device_uuid=mig_uuid,
                    physical_gpu_uuid=current_gpu_uuid,
                    gpu_index=current_gpu_idx,
                    mig_device_index=mig_idx,
                    profile_name=profile_name,
                    nominal_vram_gb=nominal_vram_gb,
                    compute_capacity=compute_capacity,
                    is_simulated=False,
                )
            )
    return devices


def build_simulated_devices(host: str) -> list[DiscoveredDevice]:
    sim_gpu_uuid = "GPU-SIM-B200-00000000-0000-0000-0000-000000000000"
    return [
        DiscoveredDevice(
            mode=GPUMode.SIMULATED.value,
            host=host,
            device_type="NVIDIA B200 (Simulated MIG)",
            device_uuid="SIM-B200-0-1G23GB-01",
            physical_gpu_uuid=sim_gpu_uuid,
            gpu_index=0,
            mig_device_index=0,
            profile_name="1g.23gb",
            nominal_vram_gb=23,
            compute_capacity="1/7 SMs (1g)",
            is_simulated=True,
        ),
        DiscoveredDevice(
            mode=GPUMode.SIMULATED.value,
            host=host,
            device_type="NVIDIA B200 (Simulated MIG)",
            device_uuid="SIM-B200-0-1G23GB-02",
            physical_gpu_uuid=sim_gpu_uuid,
            gpu_index=0,
            mig_device_index=1,
            profile_name="1g.23gb",
            nominal_vram_gb=23,
            compute_capacity="1/7 SMs (1g)",
            is_simulated=True,
        ),
        DiscoveredDevice(
            mode=GPUMode.SIMULATED.value,
            host=host,
            device_type="NVIDIA B200 (Simulated MIG)",
            device_uuid="SIM-B200-0-2G45GB-01",
            physical_gpu_uuid=sim_gpu_uuid,
            gpu_index=0,
            mig_device_index=2,
            profile_name="2g.45gb",
            nominal_vram_gb=45,
            compute_capacity="2/7 SMs (2g)",
            is_simulated=True,
        ),
    ]


class GPUDiscoveryService:
    def __init__(self, settings: Settings, smi_runner: NvidiaSmiRunner | None = None):
        self.settings = settings
        self.smi_runner = smi_runner or SubprocessNvidiaSmiRunner()

    def discover_for_mode(self) -> tuple[list[DiscoveredDevice], bool]:
        """Returns (discovered_devices, discovery_succeeded)."""
        mode = self.settings.gpu_mode
        host = self.settings.resolved_host_label

        if mode == GPUMode.SIMULATED:
            return build_simulated_devices(host), True

        try:
            list_output = self.smi_runner.run_list_gpus()
            if mode == GPUMode.SPARK:
                try:
                    csv_output = self.smi_runner.run_query_gpu_csv()
                except Exception as exc:
                    logger.warning("nvidia-smi --query-gpu failed (continuing with -L): %s", exc)
                    csv_output = None
                return parse_spark_devices(list_output, csv_output, host), True

            if mode == GPUMode.B200_MIG:
                return parse_b200_mig_devices(list_output, host), True
        except Exception as exc:
            logger.error("Hardware GPU discovery failed in mode %s: %s", mode.value, exc)
            return [], False

        return [], False

    def sync_inventory(self, db: Session) -> list[GPUDevice]:
        """Read-only discovery synchronization into gpu_devices."""
        mode = self.settings.gpu_mode.value
        discovered, ok = self.discover_for_mode()
        now = datetime.now(timezone.utc)

        existing_rows = db.scalars(
            select(GPUDevice).where(GPUDevice.mode == mode).with_for_update()
        ).all()
        existing_by_uuid = {row.device_uuid: row for row in existing_rows}

        active_device_ids = set(
            db.scalars(
                select(WorkspaceSession.device_id).where(
                    WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES)
                )
            ).all()
        )

        seen_uuids: set[str] = set()
        if ok:
            for item in discovered:
                seen_uuids.add(item.device_uuid)
                row = existing_by_uuid.get(item.device_uuid)
                if row is None:
                    row = GPUDevice(
                        mode=item.mode,
                        host=item.host,
                        device_type=item.device_type,
                        device_uuid=item.device_uuid,
                        physical_gpu_uuid=item.physical_gpu_uuid,
                        gpu_index=item.gpu_index,
                        mig_device_index=item.mig_device_index,
                        profile_name=item.profile_name,
                        nominal_vram_gb=item.nominal_vram_gb,
                        compute_capacity=item.compute_capacity,
                        is_simulated=item.is_simulated,
                        is_present=True,
                        status="available",
                        last_seen_at=now,
                    )
                    db.add(row)
                else:
                    row.host = item.host
                    row.device_type = item.device_type
                    row.physical_gpu_uuid = item.physical_gpu_uuid
                    row.gpu_index = item.gpu_index
                    row.mig_device_index = item.mig_device_index
                    row.profile_name = item.profile_name
                    row.nominal_vram_gb = item.nominal_vram_gb
                    row.compute_capacity = item.compute_capacity
                    row.is_simulated = item.is_simulated
                    row.is_present = True
                    row.last_seen_at = now
                    if row.status == "offline" and row.id not in active_device_ids:
                        row.status = "available"

        # Any device in current mode not seen in discovery (or if discovery failed)
        for row in existing_rows:
            if row.device_uuid not in seen_uuids:
                row.is_present = False
                if row.id not in active_device_ids:
                    row.status = "offline"

        db.flush()
        return db.scalars(
            select(GPUDevice)
            .where(GPUDevice.mode == mode)
            .order_by(GPUDevice.gpu_index.asc(), GPUDevice.mig_device_index.asc(), GPUDevice.device_uuid.asc())
        ).all()
