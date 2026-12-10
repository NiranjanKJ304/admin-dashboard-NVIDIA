# Campus GPU Lab — Technical Architecture & Implementation Guide

This document explains how **Campus GPU Lab** is built internally: service topology, network isolation, PostgreSQL schema and concurrency locks, GPU discovery and MIG/Spark hardware partitioning, Keycloak user/password/OIDC management, JupyterHub `DockerSpawner` enforcement, lifecycle reconciliation, and security boundaries.

---

## 1. System Architecture & Service Topology

Campus GPU Lab runs as a multi-service Docker Compose application where **only the Nginx reverse proxy publishes a host port** (`${APP_PORT:-8080}:80`). All internal services communicate exclusively over an isolated Docker bridge network (`campus-gpu-lab_internal` by default).

```mermaid
flowchart LR
    Browser["Browser (Admin / Student)"] -->|"HTTP :8080"| Proxy["Nginx Reverse Proxy (proxy:80)"]

    subgraph InternalNet["Docker Bridge Network: campus-gpu-lab_internal"]
        Proxy -->|"/"| Frontend["React + Vite SPA (frontend:80)"]
        Proxy -->|"/api/"| Backend["FastAPI Control Plane (backend:8000)"]
        Proxy -->|"/auth/"| Keycloak["Keycloak 26 OIDC (keycloak:8080)"]
        Proxy -->|"/hub/ & /user/ (HTTP + WS)"| Hub["JupyterHub 5 + CampusGPULabSpawner (jupyterhub:8000)"]

        Backend -->|"SQLAlchemy / psycopg"| Postgres["PostgreSQL 16 (postgres:5432)"]
        Keycloak -->|"JDBC"| Postgres
        Hub -->|"psycopg2"| Postgres

        Backend -->|"Service Token / REST"| Hub
        Backend -->|"Service Account / Admin REST"| Keycloak
        Hub -->|"X-Launcher-Secret /api/internal/spawner/*"| Backend
        Hub -->|"/var/run/docker.sock"| Docker["Host Docker Engine + NVIDIA Container Toolkit"]
        Docker -->|"Spawns non-root container"| WS1["Student Container (campus-gpu-alice)"]
        Docker -->|"Spawns non-root container"| WS2["Student Container (campus-gpu-bob)"]
    end
```

### Reverse Proxy Routing ([proxy/nginx.conf](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/proxy/nginx.conf))

Serving the SPA, API, Keycloak, and JupyterHub behind a single origin eliminates cross-origin (CORS) issues and simplifies OIDC redirects:

| Path Prefix | Upstream Service | Technical Notes |
| --- | --- | --- |
| `/` | `http://frontend:80` | Static React production bundle served by Nginx (`try_files $uri $uri/ /index.html`). |
| `/api/` | `http://backend:8000` | FastAPI REST API (`proxy_read_timeout 120s`). |
| `/auth/` | `http://keycloak:8080` | Keycloak configured with `KC_HTTP_RELATIVE_PATH=/auth` and `KC_PROXY_HEADERS=xforwarded`. |
| `/hub/` | `http://jupyterhub:8000` | JupyterHub login, OAuth callback (`/hub/oauth_callback`), and hub API. |
| `/user/` | `http://jupyterhub:8000` | Authenticated student JupyterLab UI, kernels, and terminals (`Upgrade` / `Connection` WebSocket headers, `proxy_read_timeout 86400`, `client_max_body_size 128m`). |

Large reverse-proxy header buffers (`proxy_buffer_size 128k`, `proxy_buffers 4 256k`, `proxy_busy_buffers_size 256k`) prevent `502 Bad Gateway` errors caused by multi-token Keycloak/JupyterHub OIDC cookies.

### Container Startup Sequence ([docker-compose.yml](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/docker-compose.yml))

1. **`postgres` (`postgres:16-alpine`)**: Runs [postgres/init-databases.sh](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/postgres/init-databases.sh) to create three separate databases on one PostgreSQL instance: `campus_gpu_lab` (app), `keycloak` (IAM), and `jupyterhub` (Hub session/proxy state).
2. **`keycloak` (`quay.io/keycloak/keycloak:26.0.7`)**: Runs [keycloak/entrypoint.sh](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/keycloak/entrypoint.sh), renders [keycloak/realm-export.json.tpl](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/keycloak/realm-export.json.tpl) using `awk` `ENVIRON[...]` substitution, and starts Keycloak with `--import-realm`.
3. **`backend` ([backend/Dockerfile](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/Dockerfile))**: Runs `alembic upgrade head` via [backend/entrypoint.sh](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/entrypoint.sh), then starts Uvicorn (`app.main:app`). On lifespan startup, FastAPI executes an initial hardware discovery + orphan reconciliation pass and starts the background reconciliation loop.
4. **`workspace-image`**: A one-shot build service (`command: ["/bin/sh", "-c", "exit 0"]`) that builds the target student notebook image (`campus-gpu-lab/workspace-cpu:latest` by default, or `workspace-spark:latest` / `workspace-b200:latest` via Compose overrides) before `jupyterhub` starts (`condition: service_completed_successfully`).
5. **`jupyterhub` ([jupyterhub/Dockerfile](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/jupyterhub/Dockerfile))**: Starts JupyterHub 5.2.1 with `GenericOAuthenticator` and `CampusGPULabSpawner`. Only `jupyterhub` mounts `/var/run/docker.sock`.
6. **`frontend` & `proxy`**: Serves the compiled SPA and exposes `${APP_PORT:-8080}:80`.

---

## 2. Database Schema & Concurrency Control

The PostgreSQL schema is managed with SQLAlchemy 2.0 ([backend/app/models.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/models.py)) and Alembic ([backend/alembic/versions/0001_initial_schema.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/alembic/versions/0001_initial_schema.py)).

### Tables & Relationships

```mermaid
erDiagram
    users ||--o{ assignments : "student_id / assigned_by_id / revoked_by_id"
    users ||--o{ workspace_sessions : "student_id"
    gpu_devices ||--o{ workspace_sessions : "device_id"
    assignments ||--o{ workspace_sessions : "assignment_id"
    users ||--o{ audit_logs : "actor_id"

    users {
        uuid id PK
        string keycloak_sub UK
        string username UK
        string email
        string full_name
        string role "admin | student"
        boolean is_enabled
        boolean must_change_password
    }

    gpu_devices {
        uuid id PK
        string mode "SIMULATED | SPARK | B200_MIG"
        string host
        string device_type
        string device_uuid UK
        string physical_gpu_uuid
        int gpu_index
        int mig_device_index
        string profile_name
        int nominal_vram_gb "nullable (unified memory)"
        string compute_capacity
        boolean is_simulated
        boolean is_present
        string status "available | reserved | in_use | offline"
    }

    assignments {
        uuid id PK
        uuid student_id FK
        string mode
        string profile_name
        string status "active | revoked | expired"
        timestamptz expires_at
        uuid assigned_by_id FK
        uuid revoked_by_id FK
    }

    workspace_sessions {
        uuid id PK
        uuid student_id FK
        uuid assignment_id FK
        uuid device_id FK
        string exclusive_group_key
        string mode
        string status "pending | starting | running | stopping | stopped | revoked | expired | failed"
        string stop_reason
        string workspace_url
        string container_id
        string container_name
        string volume_name
        text error_message
    }

    audit_logs {
        uuid id PK
        uuid actor_id FK
        string actor_username
        string action
        string target_type
        string target_id
        string target_label
        json details
        timestamptz created_at
    }
```

### Preventing Double Allocation & Race Conditions

Allocation logic lives in `reserve_session_for_student` ([backend/app/services/allocation.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/services/allocation.py)) and relies on **two defense-in-depth layers**:

1. **PostgreSQL Partial Unique Indexes** (enforced at commit time regardless of application concurrency):
   - `uq_one_active_assignment_per_student` on `assignments (student_id) WHERE status = 'active'` — guarantees at most one active profile assignment per student.
   - `uq_active_session_per_student` on `workspace_sessions (student_id) WHERE status IN ('pending', 'starting', 'running', 'stopping')` — guarantees at most one active workspace per student.
   - `uq_active_session_per_device` on `workspace_sessions (device_id) WHERE status IN ('pending', 'starting', 'running', 'stopping')` — prevents two sessions from reserving the same `gpu_devices` row.
   - `uq_active_session_exclusive_group` on `workspace_sessions (exclusive_group_key) WHERE status IN ('pending', 'starting', 'running', 'stopping')`:
     - In `SPARK` mode, `exclusive_group_key` is set to `device.physical_gpu_uuid`, guaranteeing at the database level that **only one workspace can run per physical Spark GPU**.
     - In `B200_MIG` and `SIMULATED` modes, `exclusive_group_key` is set to `device.device_uuid`, allowing multiple MIG slices on the same physical GPU to run concurrently on distinct MIG UUIDs.

2. **Row-Level Pessimistic Locking (`SELECT ... FOR UPDATE SKIP LOCKED`)**:
   - Inside `reserve_session_for_student`, the student row, existing active session, and active assignment are locked with `.with_for_update()`.
   - When selecting an available device matching `(mode, profile_name)`, the query uses `.with_for_update(skip_locked=True).limit(1)`:
     - If Student A and Student B simultaneously click Launch for the last available device, Transaction A locks that `gpu_devices` row while Transaction B skips the locked row, sees zero remaining available rows, and returns HTTP `409 Conflict` (`error_code: "GPU_BUSY"`).
     - If the *same* student double-clicks Launch concurrently, `IntegrityError` on `uq_active_session_per_student` rolls back and re-fetches the existing active session idempotently.

3. **Explicit `db.flush()` Before Device Release**:
   - The SQLAlchemy session factory in [backend/app/database.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/database.py) sets `autoflush=False`.
   - `finalize_session_stopped` and `mark_session_failed` update `session.status` to a terminal state and call `db.flush()` **before** `_release_device_if_idle` queries `WorkspaceSession.status.in_(ACTIVE_SESSION_STATUSES)`, ensuring the device is released atomically in the same transaction without seeing stale in-memory state.

---

## 3. GPU Modes, Splitting, Discovery, and Hardware Attachment

GPU behavior is controlled by `GPU_MODE` (`SIMULATED` | `SPARK` | `B200_MIG`) in [backend/app/config.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/config.py). Assignment, reservation, session lifecycle, and audit logging share the exact same code paths across all modes.

| Mode | Discovery Mechanism | Profile(s) Exposed | `exclusive_group_key` | Container Image | GPU Runtime Attachment |
| --- | --- | --- | --- | --- | --- |
| `SIMULATED` | Seeded in `build_simulated_devices()` | `1g.23gb` (x2), `2g.45gb` (x1) | `device_uuid` | `./workspaces/cpu-sim/Dockerfile` (`minimal-notebook:python-3.11`) | None (CPU-only; `NVIDIA_VISIBLE_DEVICES=void`, `CUDA_VISIBLE_DEVICES=""`) |
| `SPARK` | Read-only `nvidia-smi -L` + `--query-gpu` | `Full Spark GPU` | `physical_gpu_uuid` | `./workspaces/gpu-notebook/Dockerfile` (`nvcr.io/nvidia/pytorch:25.11-py3`) | `DeviceRequest(device_ids=[GPU-...], capabilities=[["gpu","compute","utility"]])` |
| `B200_MIG` | Read-only `nvidia-smi -L` MIG lines | Host MIG profiles (e.g. `1g.23gb`, `2g.45gb`, `3g.90gb`) | `device_uuid` (`MIG-...`) | `./workspaces/gpu-notebook/Dockerfile` (`nvcr.io/nvidia/pytorch:25.11-py3`) | `DeviceRequest(device_ids=[MIG-...], capabilities=[["gpu","compute","utility"]])` |

### How GPU Splitting Works (`B200_MIG` vs. `SPARK` vs. `SIMULATED`)

1. **Hardware Splitting Happens Externally on the Host (B200 MIG)**:
   - Campus GPU Lab **never** runs `nvidia-smi -mig` or `nvidia-smi mig -cgi` (inventory discovery is strictly read-only).
   - On an NVIDIA B200 server, the system administrator partitions the physical GPU into hardware-isolated Multi-Instance GPU (MIG) slices outside the app (e.g., `sudo nvidia-smi -i 0 -mig 1` and `sudo nvidia-smi mig -i 0 -cgi 1g.23gb,1g.23gb,2g.45gb -C`).
   - Each MIG slice gets its own hardware SM slice allocation, dedicated HBM3e VRAM partition, and unique `MIG-...` UUID.

2. **Read-Only Discovery & Profile Metadata Parsing ([gpu_discovery.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/services/gpu_discovery.py))**:
   - **`backend` Container Visibility**: In [docker-compose.spark.yml](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/docker-compose.spark.yml) and [docker-compose.b200.yml](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/docker-compose.b200.yml), the `backend` service is granted `capabilities: [utility]` (`NVIDIA_DRIVER_CAPABILITIES=utility`) so NVIDIA Container Toolkit injects `nvidia-smi` without giving `backend` compute access, privileged flags, or the Docker socket.
   - **Regex Parsing**:
     - `GPU_LINE_RE` matches `GPU <idx>: <name> (UUID: GPU-...)`.
     - `MIG_LINE_RE` matches indented `MIG <profile> Device <idx>: (UUID: MIG-...)`.
     - `B200_MIG_PROFILE_SPECS` maps B200 profiles (`1g.23gb`, `1g.23gb+me`, `1g.45gb`, `2g.45gb`, `3g.90gb`, `4g.90gb`, `7g.180gb`) to separate `nominal_vram_gb` and `compute_capacity` fields (with `GENERIC_MIG_PROFILE_RE` fallback).
     - On DGX Spark (`SPARK`), `parse_nvidia_smi_query_csv` handles `[N/A]` unified memory gracefully (`nominal_vram_gb = None`, rendered as `N/A (Unified)` in the UI).
   - **Missing Device Handling**: During `sync_inventory`, any previously recorded device whose UUID is absent from `nvidia-smi -L` is marked `is_present = False` and (if idle) `status = 'offline'`. Attempting to launch a session when no `is_present == True` device exists for the assigned profile fails with `409 DEVICE_OFFLINE`.

3. **Container Device Attachment (`CampusGPULabSpawner`)**:
   - In `SPARK` and `B200_MIG` modes, `CampusGPULabSpawner.start()` passes `docker.types.DeviceRequest(device_ids=[device_uuid], capabilities=[["gpu", "compute", "utility"]])` in `extra_host_config["device_requests"]` and sets `NVIDIA_VISIBLE_DEVICES = device_uuid`.
   - Using `DeviceRequest(device_ids=[...])` instructs NVIDIA Container Toolkit at container creation time to mount **only that exact GPU or MIG device node** into the container—unlike `CUDA_VISIBLE_DEVICES` alone, which is merely an unprivileged environment variable that a user could unset inside a terminal.
   - For **DGX Spark**, `workspaces/gpu-notebook/Dockerfile` layers `jupyterhub==5.2.1` and `jupyterlab` on `nvcr.io/nvidia/pytorch:25.11-py3` (multi-arch `linux/arm64` + `linux/amd64` with native Grace Blackwell `sm_121` kernels and CUDA 13.x runtime compatibility) without reinstalling or overwriting NGC's `torch` binaries.

---

## 4. User Management, Identity Linking, and Password Management

Identity, authentication, and credential policies are split cleanly between **Keycloak** (source of truth for passwords, MFA/required actions, OIDC tokens, and SSO sessions) and **PostgreSQL `users`** (local authorization state, profile assignment targets, and audit trail), linked by the immutable Keycloak UUID `keycloak_sub`.

### Keycloak Realm & Clients ([keycloak/realm-export.json.tpl](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/keycloak/realm-export.json.tpl))

- **Realm Policies**: `registrationAllowed: false`, `resetPasswordAllowed: false`, `accessTokenLifespan: 900` (15m), `ssoSessionIdleTimeout: 3600` (1h), `ssoSessionMaxLifespan: 28800` (8h).
- **Realm Roles**: `admin` and `student`, mapped into ID tokens, access tokens, and userinfo via `oidc-usermodel-realm-role-mapper` (`claim.name: "roles"`).
- **Clients**:
  1. `campus-web` (`publicClient: true`): Used by the React SPA with **Authorization Code + PKCE (`S256`)** (`directAccessGrantsEnabled: false`).
  2. `jupyterhub` (`publicClient: false`): Used by JupyterHub's `GenericOAuthenticator` (`redirectUris: ["${PUBLIC_BASE_URL}/hub/oauth_callback"]`).
  3. `campus-backend` (`serviceAccountsEnabled: true`): Confidential `client_credentials` client whose service account (`service-account-campus-backend`) holds Keycloak `realm-management` client roles (`manage-users`, `view-users`, `query-users`, `query-groups`, `view-realm`).

### Account Creation & Temporary Password Enforcement

```mermaid
sequenceDiagram
    actor Admin
    participant UI as Admin UI / CLI
    participant API as FastAPI Backend
    participant KC as Keycloak Admin REST API
    participant DB as PostgreSQL (users)

    Admin->>UI: Create student (username, full_name, email, temp_password)
    UI->>API: POST /api/admin/students
    API->>KC: POST /admin/realms/{realm}/users (requiredActions: ["UPDATE_PASSWORD"])
    KC-->>API: Location header -> keycloak_sub (UUID)
    API->>KC: PUT /users/{sub}/reset-password (temporary: true)
    API->>KC: POST /users/{sub}/role-mappings/realm ([student])
    API->>DB: INSERT users (keycloak_sub, is_enabled=true, must_change_password=true)
    API->>DB: INSERT audit_logs (action="student_created")
    API-->>UI: 201 Created (StudentResponse)
```

- **First Admin Bootstrap**: Created via [backend/app/cli.py](file:///C:/Users/FBS/OneDrive - FORTRISE BUSINESS SOLUTIONS PRIVATE LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/cli.py) (`python -m app.cli create-admin`), which creates the user in Keycloak (`temporary_password=False` by default for admins unless omitted) with the `admin` realm role and writes the linked `users` row.
- **Temporary Passwords for Students**: Both `POST /api/admin/students` and `python -m app.cli create-student` pass `temporary_password=True` to `KeycloakAdminClient.create_user` ([backend/app/services/keycloak_admin.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/services/keycloak_admin.py)). This sets `requiredActions: ["UPDATE_PASSWORD"]` and `temporary: true` on the password credential.
- **First-Login Password Update Flow**:
  1. Student clicks **Sign in with Campus Account** in the SPA ([frontend/src/auth/oidc.ts](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/frontend/src/auth/oidc.ts)), generating a 48-byte Web Crypto `code_verifier` and `S256` `code_challenge`.
  2. Keycloak verifies the temporary password and immediately prompts the student to set a new password before redirecting back with the authorization code.
  3. On the first authenticated API request (`/api/me` or `/api/student/dashboard`), `get_current_user` ([backend/app/auth.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/auth.py)) validates the JWT signature against Keycloak's JWKS (`PyJWKClient`, cached 300s), checks `iss`, looks up `User` by `keycloak_sub`, and updates `must_change_password = False` in PostgreSQL.
  4. **Username Collision Safety**: If `keycloak_sub` is not yet in `users` (e.g., an admin created directly in Keycloak UI), `get_current_user` verifies the `username` does not already belong to a different `keycloak_sub` before JIT-creating the local `User` record.

### Account Disable & Immediate Revocation

When an administrator calls `POST /api/admin/students/{student_id}/disable`:
1. `KeycloakAdminClient.set_user_enabled(keycloak_sub=..., enabled=False)` sets `enabled: false` in Keycloak **and** invokes `POST /admin/realms/{realm}/users/{sub}/logout` to invalidate active Keycloak SSO sessions and refresh tokens.
2. PostgreSQL sets `users.is_enabled = False` and records a `student_disabled` audit entry.
3. All active `workspace_sessions` for that student are immediately transitioned to `stopping` (`stop_reason="account_disabled"`) and torn down via JupyterHub.
4. Any in-flight API call using an existing JWT still within its 15-minute access token window is rejected (`403 Forbidden`) because `get_current_user` checks `user.is_enabled` on every request.

---

## 5. Workspace Launch, Direct Spawn Defense, and Lifecycle Reconciliation

### End-to-End Launch & Spawner Authorization Flow

```mermaid
sequenceDiagram
    actor Student
    participant SPA as React SPA
    participant API as FastAPI Backend
    participant DB as PostgreSQL
    participant Hub as JupyterHub
    participant Spawner as CampusGPULabSpawner
    participant Docker as Docker + NVIDIA Runtime

    Student->>SPA: Click "Launch JupyterLab"
    SPA->>API: POST /api/student/sessions/launch
    API->>DB: reserve_session_for_student() [FOR UPDATE SKIP LOCKED]
    DB-->>API: Session(status="pending"), Device(status="reserved")
    API->>Hub: POST /hub/api/users/{username}/server
    Hub->>Spawner: start() [ignores user_options]
    Spawner->>API: POST /api/internal/spawner/authorize (X-Launcher-Secret)
    API->>DB: Validate assignment/device, set session="starting"
    API-->>Spawner: {session_id, device_uuid, attach_gpu, image, volume_name}
    Spawner->>Docker: Create & start non-root container + DeviceRequest + named volume
    Docker-->>Spawner: Container running
    Spawner->>API: POST /api/internal/spawner/mark-running
    alt Session was revoked/stopped mid-start
        API-->>Spawner: {should_stop: true}
        Spawner->>Docker: super().stop(now=True) + mark-stopped
    else Session valid
        API->>DB: session="running", device="in_use"
        API-->>Spawner: {should_stop: false}
    end
    Hub-->>API: 201/202
    API-->>SPA: {session, workspace_url: "/user/{username}/lab"}
```

### Defending Direct JupyterHub Spawn Requests

If a student bypasses the React dashboard and visits `/hub/spawn` or `/hub/login` directly:
- `c.Spawner.options_form = None` disables user option forms, and `CampusGPULabSpawner.start()` resets `self.user_options = {}`.
- `CampusGPULabSpawner.start()` always calls `POST /api/internal/spawner/authorize` authenticated by `X-Launcher-Secret` (validated via `hmac.compare_digest` in `verify_internal_launcher_secret`).
- The backend accepts only `username` and `keycloak_sub` (`SpawnerAuthorizeRequest`)—student requests cannot supply a device UUID, container image, or Docker options.
- If the student has no assignment, an expired/revoked assignment, a disabled account, an offline device, or all matching devices are busy, `/authorize` returns `403` or `409`, and `CampusGPULabSpawner.start()` aborts by raising `tornado.web.HTTPError(403)`.

### Stop, Revoke, Expiry, and Restart Reconciliation

- **Reserve Until Container Stops**: `initiate_session_stop` marks `session.status = 'stopping'` and commits *without* freeing the device. While `status == 'stopping'`, all three active-session partial unique indexes keep the student, device, and exclusive GPU group locked. Only after `JupyterHubClient.stop_server` confirms `204`/`404` or `CampusGPULabSpawner.stop()` calls `/api/internal/spawner/mark-stopped` does `finalize_session_stopped` release `gpu_devices.status` back to `available`.
- **JupyterHub State Persistence**: `CampusGPULabSpawner` stores `campus_session_id` inside JupyterHub's persistent state (`get_state` / `load_state`) backed by PostgreSQL (`JUPYTERHUB_DB_URL`), so even if JupyterHub restarts while containers are running, subsequent `stop()` calls still report the correct `session_id` to `/api/internal/spawner/mark-stopped`.
- **Background & Startup Reconciler (`reconcile_state` in [allocation.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/services/allocation.py))**:
  Runs at backend startup and every `RECONCILE_INTERVAL_SECONDS` (default 15s) to:
  1. Refresh read-only hardware GPU/MIG inventory (`sync_inventory`).
  2. Mark active assignments past `expires_at` as `expired`, log `assignment_expired`, and stop any active sessions tied to them (`reason="assignment_expired"`).
  3. Stop active sessions belonging to disabled students (`reason="account_disabled"`).
  4. Compare `pending`/`starting`/`running`/`stopping` DB sessions against JupyterHub (`get_server_state`): finalize vanished stopping/running sessions, retry stuck stops, and fail/release `pending`/`starting` sessions exceeding `SESSION_STARTUP_TIMEOUT_SECONDS` (default 120s).
  5. Sweep JupyterHub (`list_active_servers`) to stop any orphaned Hub container that has no active DB session.
  6. Reset any `gpu_devices` stuck in `reserved`/`in_use` with no active DB session back to `available` (or `offline` if `is_present=False`).

---

## 6. Container Security, RBAC, and Workspace Isolation

### Student Container Hardening ([campus_spawner.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/jupyterhub/campus_spawner.py))

| Control | Implementation |
| --- | --- |
| Non-root Execution | `extra_create_kwargs["user"] = "1000:100"` (`jovyan`), `GRANT_SUDO=no`. |
| Kernel Privilege Drop | `privileged: False`, `cap_drop: ["ALL"]`, `security_opt: ["no-new-privileges:true"]`. |
| Host / Socket Isolation | No `/var/run/docker.sock` and no host filesystem bind mounts inside student containers. |
| Persistent Storage | Private Docker named volume `campus-gpu-vol-<student.id.hex[:16]>` mounted at `/home/jovyan/work`, preserving notebooks across stops, revokes, and reassignments. |
| Ephemeral Container Cleanup | `self.remove = True` removes stopped student containers automatically while preserving the named volume. |

### Role & Ownership Enforcement

- **FastAPI RBAC ([backend/app/auth.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/app/auth.py))**:
  - `/api/admin/*` endpoints depend on `require_admin` (`user.role == "admin"` and `is_enabled == True`).
  - `/api/student/*` endpoints depend on `require_student` (`user.role == "student"` and `is_enabled == True`).
  - `/api/student/sessions/{session_id}` and `/api/student/assignments/{assignment_id}` verify `record.student_id == student.id`, returning `403 Forbidden` on cross-student access attempts.
- **JupyterHub Scope Isolation ([jupyterhub_config.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/jupyterhub/jupyterhub_config.py))**:
  - `GenericOAuthenticator` sets `allowed_groups = ["student"]` (with `auth_state_groups_key = "oauth_user.roles"`), restricting Hub login to enabled students.
  - Default JupyterHub `user` role restricts each student exclusively to their own `/user/{username}/...` route; JupyterHub rejects cross-student URL requests with `403`.
  - The FastAPI backend authenticates to JupyterHub using `JUPYTERHUB_SERVICE_API_TOKEN` with scopes `["admin:users", "admin:servers", "list:users", "read:users", "servers"]` (no `access:servers` UI browsing scope).

---

## 7. API Endpoints & Configuration Reference

### Backend API Routes

| Group | Method & Path | Purpose | Auth / Role |
| --- | --- | --- | --- |
| System | `GET /api/health` | DB connectivity probe (`SELECT 1`) | Public |
| System | `GET /api/system/info` | Active `gpu_mode`, `mode_label`, isolation notice, OIDC config | Public |
| System | `GET /api/me` | Current user profile & role; flips `must_change_password=False` on login | Authenticated |
| Admin | `GET /api/admin/students`, `POST /api/admin/students` | List students / create student in Keycloak + DB | `admin` |
| Admin | `POST /api/admin/students/{id}/enable`, `.../disable` | Enable or disable student (with Keycloak logout + session stop) | `admin` |
| Admin | `GET /api/admin/inventory`, `GET /api/admin/profiles` | Refresh/list GPU devices & grouped profile capacity summaries | `admin` |
| Admin | `GET /api/admin/assignments`, `POST /api/admin/assignments` | List assignments / assign profile with expiry | `admin` |
| Admin | `POST /api/admin/assignments/{id}/revoke` | Revoke assignment and stop active workspace session | `admin` |
| Admin | `GET /api/admin/sessions`, `POST /api/admin/sessions/{id}/stop` | List sessions / stop active session | `admin` |
| Admin | `GET /api/admin/audit-logs` | View audit trail (`actor_username`, `action`, `target`, `details`) | `admin` |
| Student | `GET /api/student/dashboard` | View own assignment, session status, and availability message | `student` |
| Student | `POST /api/student/sessions/launch`, `POST /api/student/sessions/stop` | Reserve GPU & launch or stop own workspace | `student` |
| Student | `GET /api/student/sessions/{id}`, `GET /api/student/assignments/{id}` | Ownership-verified single-record lookup (`403` if not owner) | `student` |
| Internal | `POST /api/internal/spawner/authorize` | Server-side spawn authorization & GPU/image/volume resolution | `X-Launcher-Secret` |
| Internal | `POST /api/internal/spawner/mark-running`, `.../mark-stopped`, `.../mark-failed` | Container lifecycle callbacks from `CampusGPULabSpawner` | `X-Launcher-Secret` |

### Key Environment Variables ([.env.example](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/.env.example))

- **Entry & Mode**: `APP_PORT`, `PUBLIC_BASE_URL`, `GPU_MODE` (`SIMULATED` | `SPARK` | `B200_MIG`), `LAB_HOST_LABEL`.
- **PostgreSQL**: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_APP_DB`, `POSTGRES_KEYCLOAK_DB`, `POSTGRES_JUPYTERHUB_DB`.
- **Keycloak**: `KEYCLOAK_ADMIN`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_REALM`, `KEYCLOAK_SPA_CLIENT_ID`, `KEYCLOAK_JUPYTERHUB_CLIENT_ID`, `KEYCLOAK_JUPYTERHUB_CLIENT_SECRET`, `KEYCLOAK_BACKEND_CLIENT_ID`, `KEYCLOAK_BACKEND_CLIENT_SECRET`.
- **JupyterHub & Spawner**: `JUPYTERHUB_CRYPT_KEY`, `JUPYTERHUB_SERVICE_API_TOKEN`, `INTERNAL_LAUNCHER_SECRET`, `DOCKER_NETWORK_NAME`, `SIMULATED_WORKSPACE_IMAGE`, `SPARK_WORKSPACE_IMAGE`, `SPARK_BASE_IMAGE`, `B200_WORKSPACE_IMAGE`, `B200_BASE_IMAGE`.
- **Lifecycle Timers**: `RECONCILE_INTERVAL_SECONDS` (15), `SESSION_STARTUP_TIMEOUT_SECONDS` (120), `DEFAULT_ASSIGNMENT_HOURS` (4).

---

## 8. Test Verification Architecture

Automated tests in [backend/tests](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests) spin up an isolated temporary PostgreSQL instance (or connect via `TEST_DATABASE_URL`), apply `alembic upgrade head`, and run against real PostgreSQL constraints and locks using mocked Keycloak, JupyterHub, and `nvidia-smi` interfaces:

- [test_gpu_discovery.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests/test_gpu_discovery.py): Validates `SIMULATED`, `SPARK` (`[N/A]` unified memory + offline detection), and `B200_MIG` (`nvidia-smi -L` MIG parsing + missing device detection).
- [test_allocation_concurrency.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests/test_allocation_concurrency.py): Validates simultaneous multi-thread contention on the last device, idempotent double-click handling, Spark single-GPU exclusivity, device reservation held while `stopping`, and distinct B200 MIG UUID allocation.
- [test_auth_and_rbac.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests/test_auth_and_rbac.py): Validates role separation, cross-student `403` isolation, direct `/api/internal/spawner/authorize` enforcement, account disable cascading stop/logout, and `CampusGPULabSpawner` non-root/capability/`DeviceRequest` configuration.
- [test_lifecycle_reconciliation.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests/test_lifecycle_reconciliation.py): Validates expiry sweeps, orphaned Hub container cleanup, stale reservation release, and start-vs-revoke race handling (`should_stop=True`).
- [test_api_end_to_end.py](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/backend/tests/test_api_end_to_end.py): Exercises the full admin + two-student lifecycle, volume persistence across stop/revoke/reassign, and audit log coverage.
- [frontend/src/test/App.test.tsx](file:///C:/Users/FBS/OneDrive%20-%20FORTRISE%20BUSINESS%20SOLUTIONS%20PRIVATE%20LIMITED/Desktop/fbs-projects/nvidia%20dashboard/frontend/src/test/App.test.tsx): Validates React UI rendering for `Simulation` banner, Admin tabs/profile capacity display, and Student GPU busy/persistence states.
