# Campus GPU Lab

A multi-tenant GPU lab management portal and private JupyterLab workspace platform for universities and college labs. Administrators manage student accounts, inspect GPU/MIG inventory, grant time-limited profile assignments, and monitor/stop/revoke sessions. Students sign in with a campus username and password to launch private, persistent JupyterLab workspaces with terminal access.

---

## Architecture & Security Highlights

- **Single Published Web Entry Point:** Only the Nginx reverse proxy (`proxy`, default port `8080`) publishes a host port. PostgreSQL, Keycloak, FastAPI, JupyterHub, and the frontend communicate over a private Docker network (`campus-gpu-lab_internal`).
  - `/` -> React + TypeScript + Vite dashboard
  - `/api/` -> FastAPI control plane + PostgreSQL (Alembic migrations)
  - `/auth/` -> Keycloak OIDC identity provider
  - `/hub/` & `/user/` -> JupyterHub 5 + custom `CampusGPULabSpawner` (`DockerSpawner`)
- **Three GPU Operating Modes (`GPU_MODE`):**
  - **`SIMULATED` (Default):** Seeds simulated B200 MIG profiles (`1g.23gb` x2, `2g.45gb` x1) and runs CPU-only student workspace containers (`quay.io/jupyter/minimal-notebook:python-3.11`). Displays **Simulation** prominently in the UI. Used to verify workflow, concurrency, RBAC, and persistence without a GPU.
  - **`SPARK`:** Discovers the real NVIDIA DGX Spark GPU via read-only `nvidia-smi` and exposes a **Full Spark GPU** profile. Enforces **one active workspace per physical GPU** and attaches the exact physical GPU UUID via NVIDIA Container Toolkit (`DeviceRequest`).
  - **`B200_MIG`:** Discovers administrator-configured MIG instances (`nvidia-smi -L`) in read-only mode, exposes their profiles (`1g.23gb`, `2g.45gb`, etc.), attaches only the reserved `MIG-...` UUID, and blocks launches when an assigned MIG device goes missing/offline.
- **Database Concurrency & Lifecycle Safety:**
  - PostgreSQL row locks (`SELECT ... FOR UPDATE SKIP LOCKED`) and partial unique indexes (`uq_active_session_per_student`, `uq_active_session_per_device`, `uq_active_session_exclusive_group`, `uq_one_active_assignment_per_student`) prevent double allocation even under simultaneous launch requests.
  - Devices stay `reserved` / `in_use` until container stop completes; a background and startup reconciler cleans up expired assignments, disabled accounts, and orphaned reservations/containers after restarts.
- **Trusted Launcher & Container Isolation:**
  - Every launch path—including direct `/hub/spawn` visits—is authorized server-side by `/api/internal/spawner/authorize`. Student input never selects a device UUID, image, or Docker options.
  - Student containers run strictly non-root (`1000:100`), with `privileged: false`, `cap_drop: ["ALL"]`, `no-new-privileges:true`, private per-student persistent volumes (`campus-gpu-vol-<id>` at `/home/jovyan/work`), and **no** Docker socket or host filesystem mounts.

For deep technical details on the service topology, PostgreSQL concurrency locks, GPU/MIG splitting & discovery, Keycloak password/OIDC flows, and `CampusGPULabSpawner` internals, see [docs/TECHNICAL_ARCHITECTURE.md](docs/TECHNICAL_ARCHITECTURE.md).

---

## Validation Scope: Simulation vs. DGX Spark vs. B200 MIG

| Capability | Verified in `SIMULATED` | Verified on `SPARK` | Requires Real `B200_MIG` |
| --- | --- | --- | --- |
| Admin user/assignment/revoke/audit workflow | Yes | Yes | Yes |
| Student login, temp password change, volume persistence | Yes | Yes | Yes |
| Concurrent allocation lock & DB unique constraints | Yes | Yes | Yes |
| Direct JupyterHub spawn authorization & cross-student isolation | Yes | Yes | Yes |
| Real NVIDIA GPU UUID attachment & `cuda:0` PyTorch execution | No (CPU-only) | Yes (1 user / GPU) | Yes |
| Simultaneous multi-tenant CUDA execution on distinct MIG UUIDs | Simulated only | No (single GPU) | **Yes — real B200 required** |
| Hardware per-slice SM & VRAM OOM enforcement (`1g.23gb`, `2g.45gb`) | Simulated only | No (shared GPU) | **Yes — real B200 required** |

---

## 1. Environment Setup

Copy the template and replace all `CHANGE_ME_*` placeholders before starting:

```bash
cp .env.example .env
```

Generate strong random hex secrets (`64` hex characters = 32 bytes) for `JUPYTERHUB_CRYPT_KEY`, `JUPYTERHUB_SERVICE_API_TOKEN`, and `INTERNAL_LAUNCHER_SECRET`:

```bash
openssl rand -hex 32
```

Set real passwords/secrets for `POSTGRES_PASSWORD`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_JUPYTERHUB_CLIENT_SECRET`, and `KEYCLOAK_BACKEND_CLIENT_SECRET`.

> **Deploying on LAN / Remote Host:** Update `PUBLIC_BASE_URL` in `.env` (for example `http://dgx-spark.campus.edu:8080`) so Keycloak OIDC redirects and issuer checks match the URL in your browser.

---

## 2. Startup Commands

### Option A: Simulation Mode (Default Development / Laptop / CI)

1. Ensure `.env` has `GPU_MODE=SIMULATED`.
2. Build and start the stack:

```bash
docker compose up -d --build
```

3. Verify all services are healthy:

```bash
docker compose ps
```

Dashboard URL: **`http://localhost:8080`** (or your configured `PUBLIC_BASE_URL`).

---

### Option B: NVIDIA DGX Spark (`SPARK` Mode, ARM64)

#### DGX Spark Image Selection & Compatibility Notes

- **Workspace Base Image:** `nvcr.io/nvidia/pytorch:25.11-py3` (configured via `SPARK_BASE_IMAGE` in `.env`, wrapped by `./workspaces/gpu-notebook/Dockerfile` as `campus-gpu-lab/workspace-spark:latest`).
- **Why this image:** NVIDIA DGX Spark uses the Grace Blackwell **GB10** Superchip (**ARM64 / `aarch64`**, GPU compute capability `sm_121`). Official `nvcr.io/nvidia/pytorch:25.11-py3` is multi-architecture (`linux/arm64` + `linux/amd64`), includes native Blackwell (`sm_121`) kernels and CUDA 13.x runtime compatibility with DGX Spark drivers (580.x+), and avoids slow or failing PTX JIT fallbacks.
- **Dockerfile guarantee:** `./workspaces/gpu-notebook/Dockerfile` adds only `jupyterhub==5.2.1` and `jupyterlab` on top of the NGC base image without overwriting NGC's compiled `torch` binaries, and configures non-root user `jovyan` (`1000:100`).
- **NGC Registry Login (if required by your site):**
  ```bash
  docker login nvcr.io
  # Username: $oauthtoken
  # Password: <your NGC API key>
  ```

#### Start on DGX Spark

1. Ensure NVIDIA Container Toolkit is installed and Docker can see the GPU:
   ```bash
   nvidia-smi -L
   docker run --rm --gpus all nvidia/cuda:12.6.0-base-ubuntu24.04 nvidia-smi -L
   ```
2. Set `GPU_MODE=SPARK` and `PUBLIC_BASE_URL=http://<spark-host-or-ip>:8080` in `.env`.
3. Build and start with the Spark Compose override:

```bash
docker compose -f docker-compose.yml -f docker-compose.spark.yml up -d --build
```

Dashboard URL: **`http://<spark-host-or-ip>:8080`**.

---

### Option C: Production NVIDIA B200 (`B200_MIG` Mode)

1. Configure MIG mode and create MIG slices on the B200 host **outside** the app (read-only discovery inside app):
   ```bash
   sudo nvidia-smi -i 0 -mig 1
   sudo nvidia-smi mig -i 0 -cgi 1g.23gb,1g.23gb,2g.45gb -C
   nvidia-smi -L
   ```
2. Set `GPU_MODE=B200_MIG` and `PUBLIC_BASE_URL` in `.env`.
3. Start with the B200 Compose override:

```bash
docker compose -f docker-compose.yml -f docker-compose.b200.yml up -d --build
```

4. Complete the full hardware verification in [docs/B200_ACCEPTANCE_CHECKLIST.md](docs/B200_ACCEPTANCE_CHECKLIST.md).

---

## 3. Creating the First Admin and Demo Students

No user passwords are hardcoded in the repository or Keycloak realm template. After `keycloak` and `backend` are healthy, create your first administrator account using the backend CLI:

```bash
docker compose exec backend python -m app.cli create-admin \
  --username labadmin \
  --full-name "Lab Administrator" \
  --email labadmin@college.edu
```

*(You will be prompted securely for the admin password, minimum 8 characters.)*

### Creating Demo Students

You can create students either in the **Admin Dashboard -> Students** tab (recommended) or via the CLI. Every new student receives a **temporary password** and is required by Keycloak to set a new password on first sign-in:

```bash
docker compose exec backend python -m app.cli create-student \
  --username alice \
  --full-name "Alice Student" \
  --email alice@college.edu

docker compose exec backend python -m app.cli create-student \
  --username bob \
  --full-name "Bob Student" \
  --email bob@college.edu
```

1. Open the dashboard URL (`http://localhost:8080`) and sign in as `labadmin`.
2. Verify the mode badge (**Simulation**, **DGX Spark**, or **B200 MIG**).
3. Inspect **GPU Inventory**, assign profiles under **Assignments**, monitor **Sessions**, and inspect **Audit Log**.
4. Open a private/incognito browser window for `alice` and `bob` to sign in, change their temporary passwords on first login, and launch private JupyterLab workspaces.

---

## 4. DGX Spark Smoke Test & Two-User Verification

### Automated Smoke Test Script

Run on the DGX Spark host after starting the `SPARK` stack:

```bash
chmod +x scripts/spark_smoke_test.sh
./scripts/spark_smoke_test.sh
```

To inspect a specific live student workspace container (e.g. `campus-gpu-alice`):

```bash
./scripts/spark_smoke_test.sh campus-gpu-alice
```

Manual verification commands inside a live student workspace (or JupyterLab Terminal):

```bash
id -u   # Must print 1000 (non-root)
nvidia-smi -L
python3 -c "import torch; assert torch.cuda.is_available(); x = torch.randn(1024, 1024, device='cuda:0'); y = x @ x.T; torch.cuda.synchronize(); print(torch.cuda.get_device_name(0), float(y.sum()))"
```

### Two-User Spark Contention Test

1. In **Admin -> Assignments**, assign **Full Spark GPU** to both `alice` and `bob`.
2. Sign in as `alice` and click **Launch JupyterLab**. Confirm `alice` launches on the physical Spark GPU UUID and passes the `nvidia-smi -L` + PyTorch `cuda:0` check in JupyterLab's Terminal.
3. Sign in as `bob` in another browser session. Confirm `bob` sees **"GPU busy: all 'Full Spark GPU' resources are currently in use by other students"** and cannot launch.
4. In **Admin -> Sessions**, click **Stop** (or **Revoke**) on `alice`'s session. Confirm the GPU remains `reserved`/`in_use` until `alice`'s container stops, then returns to `available`.
5. Refresh `bob`'s page and click **Launch JupyterLab**. Confirm `bob` now launches successfully on the Spark GPU.

---

## 5. Running Tests Locally

### Backend (FastAPI + Alembic + Real PostgreSQL Concurrency & Isolation Tests)

```bash
python -m venv .venv
source .venv/bin/activate   # On Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
pytest backend/tests -v
```

*(If PostgreSQL binaries are installed locally, `conftest.py` spins up an isolated temporary PostgreSQL cluster, applies `alembic upgrade head`, and runs real multi-threaded `SELECT ... FOR UPDATE SKIP LOCKED` and unique-constraint concurrency tests. You can also set `TEST_DATABASE_URL` to point to an existing test database.)*

### Frontend (TypeScript + Vitest + Vite Production Build)

```bash
cd frontend
npm install
npm test
npm run build
```
