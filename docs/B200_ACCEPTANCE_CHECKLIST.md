# NVIDIA B200 MIG Acceptance Checklist

Use this checklist when deploying **Campus GPU Lab** onto the production Linux server with an **NVIDIA B200** GPU in `B200_MIG` mode.

> **Simulation / DGX Spark vs. B200 Verification Boundary**
>
> - **Verified in `SIMULATED` mode & automated tests:** PostgreSQL allocation locks (`SELECT ... FOR UPDATE SKIP LOCKED`) and partial unique indexes, Keycloak OIDC + RBAC, JupyterHub custom `DockerSpawner` authorization, volume persistence, expiry/revoke/disable lifecycle, restart reconciliation, and single-device concurrency error handling.
> - **Verified on DGX Spark (`SPARK` mode):** ARM64 PyTorch NGC workspace container launch, single-GPU UUID attachment via NVIDIA Container Toolkit, `nvidia-smi -L` + `cuda:0` PyTorch execution, and two-user busy/stop/relaunch contention.
> - **Requires Real NVIDIA B200 Hardware (`B200_MIG` mode):** All checks below validating simultaneous multi-tenant CUDA execution on distinct hardware MIG UUIDs, hardware per-slice SM and VRAM memory limits, and live B200 `nvidia-smi` MIG layout discovery.

---

## 1. Host & External MIG Layout Prerequisites (Outside App)

Campus GPU Lab treats MIG discovery as strictly **read-only**. Configure MIG partitioning on the B200 host before launching the stack:

- [ ] Confirm NVIDIA driver (R570+) and NVIDIA Container Toolkit (`nvidia-ctk`) are installed and Docker is configured with the NVIDIA runtime (`docker info | grep -i nvidia`).
- [ ] Enable MIG mode on the target B200 GPU(s) (requires root / GPU reset or reboot):
  ```bash
  sudo nvidia-smi -i 0 -mig 1
  ```
- [ ] Create at least two MIG GPU Instances + Compute Instances (example creating two `1g.23gb` slices and one `2g.45gb` slice):
  ```bash
  sudo nvidia-smi mig -i 0 -cgi 1g.23gb,1g.23gb,2g.45gb -C
  ```
- [ ] Verify active MIG UUIDs on the host:
  ```bash
  nvidia-smi -L
  ```
  Confirm output lists `GPU 0: NVIDIA B200 (UUID: GPU-...)` and child `MIG 1g.23gb Device ... (UUID: MIG-...)` lines.

## 2. Deployment & Read-Only Discovery Verification

- [ ] Start the stack in `B200_MIG` mode:
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.b200.yml up -d --build
  ```
- [ ] Sign in as Administrator and check the top mode banner shows **B200 MIG** (not Simulation).
- [ ] Open **GPU Inventory** and click **Refresh Discovery**:
  - [ ] Confirm each host MIG instance appears with its exact `MIG-...` UUID, profile (`1g.23gb`, `2g.45gb`, etc.), nominal VRAM (`23 GB`, `45 GB`), compute capacity (`1/7 SMs`, `2/7 SMs`), and status `available`.
  - [ ] Confirm raw unpartitioned `GPU-...` devices do **not** appear as assignable full-GPU devices in `B200_MIG` mode.

## 3. Missing / Offline MIG Device Safety Check

- [ ] Assign a `2g.45gb` profile to a test student.
- [ ] On the host (outside the app), destroy that MIG instance temporarily (or verify with an unused slice):
  ```bash
  # Example: inspect GI/CI IDs with `nvidia-smi mig -lgi` and remove the unused instance
  sudo nvidia-smi mig -i 0 -dci -gi <GI_ID> -ci <CI_ID>
  sudo nvidia-smi mig -i 0 -dgi -gi <GI_ID>
  ```
- [ ] Refresh **GPU Inventory** in the admin UI and confirm the removed MIG UUID shows status `offline`.
- [ ] Attempt to launch JupyterLab as the assigned student:
  - [ ] Confirm launch is **blocked** with a clear message reporting the assigned profile/device is missing or offline.
- [ ] Recreate the `2g.45gb` MIG instance on the host and refresh inventory; confirm status returns to `available` and launch succeeds.

## 4. Two-Student Concurrent MIG Isolation Test (Required on Real B200)

- [ ] Assign `1g.23gb` to **Student A** (`alice`) and `1g.23gb` to **Student B** (`bob`).
- [ ] Both students click **Launch JupyterLab** at the same time (or within seconds of each other).
- [ ] In **Admin -> Sessions**, verify both sessions are `running` simultaneously with **two different `MIG-...` UUIDs**.
- [ ] Open **Student A's JupyterLab Terminal** and run:
  ```bash
  nvidia-smi -L
  python3 -c "import torch; print('count=', torch.cuda.device_count(), 'name=', torch.cuda.get_device_name(0), 'mem_gb=', round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1))"
  ```
  - [ ] Confirm `nvidia-smi -L` lists **only Student A's single assigned `MIG-...` UUID** (not Student B's slice or other GPUs).
  - [ ] Confirm `torch.cuda.device_count()` equals `1` and total memory matches ~23 GB (`1g.23gb`).
- [ ] Open **Student B's JupyterLab Terminal** and run the same check:
  - [ ] Confirm `nvidia-smi -L` lists **only Student B's distinct `MIG-...` UUID**.
  - [ ] Confirm `torch.cuda.device_count()` equals `1`.
- [ ] Run simultaneous CUDA workloads in both Student A and Student B terminals (e.g., continuous matrix multiplication loop for 30+ seconds):
  ```bash
  python3 -c "
  import time, torch
  a = torch.randn(4096, 4096, device='cuda:0')
  for i in range(60):
      b = a @ a.T
      torch.cuda.synchronize()
      if i % 10 == 0:
          print('step', i, 'ok')
      time.sleep(0.5)
  "
  ```
  - [ ] Confirm both workloads execute concurrently without interference.
- [ ] Verify hardware VRAM isolation: attempt allocating >23 GB inside a `1g.23gb` workspace and confirm PyTorch raises `torch.OutOfMemoryError` without affecting Student B's workspace.

## 5. Stop One Workspace Without Disrupting the Other

- [ ] While Student B's CUDA loop is actively running, click **Stop Workspace** for Student A (from Student A UI or Admin -> Sessions).
- [ ] Confirm Student A's container stops and its `MIG-...` UUID transitions back to `available`.
- [ ] Confirm Student B's CUDA loop keeps running uninterrupted with zero CUDA errors or disconnects.
- [ ] Confirm Student A's saved notebook/files in `/home/jovyan/work` remain intact when Student A relaunches.
