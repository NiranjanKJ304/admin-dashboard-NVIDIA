from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth import VerifiedToken, get_token_verifier
from app.config import GPUMode, Settings, get_settings
from app.database import Base, get_engine, get_session_factory, init_engine
from app.dependencies import (
    get_gpu_discovery_service,
    get_jupyterhub_client,
    get_keycloak_admin,
)
from app.main import create_app
from app.models import User
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubError, JupyterHubServerState
from app.services.keycloak_admin import KeycloakAdminError, KeycloakUserRecord

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _find_pg_bin() -> Path | None:
    candidates = [
        Path(r"C:\Program Files\PostgreSQL\18\bin"),
        Path(r"C:\Program Files\PostgreSQL\17\bin"),
        Path(r"C:\Program Files\PostgreSQL\16\bin"),
    ]
    for p in candidates:
        if (p / "initdb.exe").exists() and (p / "pg_ctl.exe").exists():
            return p
    initdb = shutil.which("initdb")
    if initdb:
        return Path(initdb).parent
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def pg_database_url():
    """Spin up an isolated temporary PostgreSQL server (or use TEST_DATABASE_URL)."""
    env_url = os.environ.get("TEST_DATABASE_URL")
    if env_url:
        yield env_url
        return

    pg_bin = _find_pg_bin()
    if pg_bin is None:
        pytest.skip("PostgreSQL binaries not available for integration tests")

    pg_ctl = str(pg_bin / ("pg_ctl.exe" if os.name == "nt" else "pg_ctl"))
    initdb = str(pg_bin / ("initdb.exe" if os.name == "nt" else "initdb"))
    createdb = str(pg_bin / ("createdb.exe" if os.name == "nt" else "createdb"))

    tmp_dir = tempfile.mkdtemp(prefix="campus_gpu_pg_")
    data_dir = os.path.join(tmp_dir, "data")
    log_file = os.path.join(tmp_dir, "postgres.log")
    port = _free_port()

    try:
        subprocess.run(
            [
                initdb,
                "-D",
                data_dir,
                "-U",
                "postgres",
                "-A",
                "trust",
                "--encoding=UTF8",
                "--no-locale",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                pg_ctl,
                "-D",
                data_dir,
                "-l",
                log_file,
                "-o",
                f"-p {port} -h 127.0.0.1",
                "start",
                "-w",
            ],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [createdb, "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "campus_gpu_lab_test"],
            check=True,
            capture_output=True,
            text=True,
        )
        yield f"postgresql+psycopg://postgres@127.0.0.1:{port}/campus_gpu_lab_test"
    finally:
        subprocess.run(
            [pg_ctl, "-D", data_dir, "-m", "immediate", "stop", "-w"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture(scope="session")
def migrated_db(pg_database_url: str) -> str:
    os.environ["DATABASE_URL"] = pg_database_url
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(alembic_cfg, "head")
    init_engine(pg_database_url)
    return pg_database_url


@pytest.fixture()
def db_session(migrated_db: str):
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE audit_logs, workspace_sessions, assignments, gpu_devices, users RESTART IDENTITY CASCADE"
            )
        )
    factory = get_session_factory()
    session = factory()
    try:
        yield session
    finally:
        session.close()


class FakeNvidiaSmiRunner:
    def __init__(self, list_output: str = "", query_csv: str = "", fail: bool = False):
        self.list_output = list_output
        self.query_csv = query_csv
        self.fail = fail

    def run_list_gpus(self) -> str:
        if self.fail:
            raise RuntimeError("nvidia-smi not found")
        return self.list_output

    def run_query_gpu_csv(self) -> str:
        if self.fail:
            raise RuntimeError("nvidia-smi not found")
        return self.query_csv


@dataclass
class FakeKeycloakUser:
    sub: str
    username: str
    email: str | None
    full_name: str
    role: str
    enabled: bool = True
    temporary_password: bool = True
    logged_out_count: int = 0


class FakeKeycloakAdmin:
    def __init__(self):
        self.users_by_sub: dict[str, FakeKeycloakUser] = {}

    def create_user(
        self,
        *,
        username: str,
        full_name: str,
        email: str | None,
        password: str,
        role: str,
        temporary_password: bool = True,
    ) -> KeycloakUserRecord:
        for u in self.users_by_sub.values():
            if u.username == username:
                raise KeycloakAdminError(f"User '{username}' already exists in Keycloak.", status_code=409)
        sub = str(uuid.uuid4())
        rec = FakeKeycloakUser(
            sub=sub,
            username=username,
            email=email,
            full_name=full_name,
            role=role,
            enabled=True,
            temporary_password=temporary_password,
        )
        self.users_by_sub[sub] = rec
        return KeycloakUserRecord(
            keycloak_sub=sub,
            username=username,
            email=email,
            full_name=full_name,
            role=role,
            is_enabled=True,
            must_change_password=temporary_password,
        )

    def set_user_enabled(self, *, keycloak_sub: str, enabled: bool) -> None:
        if keycloak_sub in self.users_by_sub:
            self.users_by_sub[keycloak_sub].enabled = enabled
            if not enabled:
                self.logout_user(keycloak_sub=keycloak_sub)

    def logout_user(self, *, keycloak_sub: str) -> None:
        if keycloak_sub in self.users_by_sub:
            self.users_by_sub[keycloak_sub].logged_out_count += 1


@dataclass
class FakeHubState:
    servers: dict[str, JupyterHubServerState] = field(default_factory=dict)
    start_return_state: str = "running"
    stop_returns_immediately: bool = True
    fail_start_for: set[str] = field(default_factory=set)
    fail_stop_for: set[str] = field(default_factory=set)


class FakeJupyterHubClient:
    def __init__(self, state: FakeHubState | None = None):
        self.state = state or FakeHubState()
        self.started_users: list[str] = []
        self.stopped_users: list[str] = []

    def start_server(self, username: str) -> str:
        self.started_users.append(username)
        if username in self.state.fail_start_for:
            raise JupyterHubError(f"Docker container failed to start for {username}")
        ready = self.state.start_return_state == "running"
        self.state.servers[username] = JupyterHubServerState(
            exists=True,
            ready=ready,
            pending=None if ready else "spawn",
        )
        return self.state.start_return_state

    def stop_server(self, username: str) -> bool:
        self.stopped_users.append(username)
        if username in self.state.fail_stop_for:
            raise JupyterHubError(f"JupyterHub failed stopping {username}")
        if self.state.stop_returns_immediately:
            self.state.servers.pop(username, None)
            return True
        self.state.servers[username] = JupyterHubServerState(exists=True, ready=False, pending="stop")
        return False

    def get_server_state(self, username: str) -> JupyterHubServerState:
        return self.state.servers.get(username, JupyterHubServerState(exists=False, ready=False, pending=None))

    def list_active_servers(self) -> list[str]:
        return list(self.state.servers.keys())


class FakeTokenVerifier:
    def __init__(self):
        self.tokens: dict[str, VerifiedToken] = {}

    def register(self, token: str, verified: VerifiedToken) -> None:
        self.tokens[token] = verified

    def verify(self, token: str) -> VerifiedToken:
        if token not in self.tokens:
            from fastapi import HTTPException
            raise HTTPException(status_code=401, detail="Invalid test token")
        return self.tokens[token]


@pytest.fixture()
def test_env(migrated_db: str, db_session):
    settings = Settings(
        database_url=migrated_db,
        gpu_mode=GPUMode.SIMULATED,
        lab_host_label="test-sim-host",
        internal_launcher_secret="test-launcher-secret-12345",
        enable_background_reconciler=False,
    )
    smi_runner = FakeNvidiaSmiRunner()
    kc_admin = FakeKeycloakAdmin()
    jh_client = FakeJupyterHubClient()
    verifier = FakeTokenVerifier()

    # Seed an admin user in DB and token verifier
    admin_sub = str(uuid.uuid4())
    admin_user = User(
        keycloak_sub=admin_sub,
        username="admin1",
        email="admin1@campus.edu",
        full_name="Campus Admin",
        role="admin",
        is_enabled=True,
        must_change_password=False,
    )
    db_session.add(admin_user)
    db_session.commit()
    db_session.refresh(admin_user)

    verifier.register(
        "token-admin",
        VerifiedToken(
            sub=admin_sub,
            username="admin1",
            email="admin1@campus.edu",
            full_name="Campus Admin",
            roles={"admin"},
        ),
    )

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_gpu_discovery_service] = lambda: GPUDiscoveryService(settings, smi_runner)
    app.dependency_overrides[get_keycloak_admin] = lambda: kc_admin
    app.dependency_overrides[get_jupyterhub_client] = lambda: jh_client
    app.dependency_overrides[get_token_verifier] = lambda: verifier

    with TestClient(app) as client:
        yield {
            "client": client,
            "app": app,
            "db": db_session,
            "settings": settings,
            "smi": smi_runner,
            "kc": kc_admin,
            "jh": jh_client,
            "verifier": verifier,
            "admin": admin_user,
        }
