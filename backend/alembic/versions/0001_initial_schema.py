"""Initial Campus GPU Lab schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-09 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("keycloak_sub", sa.String(length=128), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'student')", name="ck_users_role"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("keycloak_sub"),
        sa.UniqueConstraint("username"),
    )
    op.create_index("ix_users_keycloak_sub", "users", ["keycloak_sub"], unique=True)
    op.create_index("ix_users_username", "users", ["username"], unique=True)

    op.create_table(
        "gpu_devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("host", sa.String(length=128), nullable=False),
        sa.Column("device_type", sa.String(length=128), nullable=False),
        sa.Column("device_uuid", sa.String(length=128), nullable=False),
        sa.Column("physical_gpu_uuid", sa.String(length=128), nullable=False),
        sa.Column("gpu_index", sa.Integer(), nullable=True),
        sa.Column("mig_device_index", sa.Integer(), nullable=True),
        sa.Column("profile_name", sa.String(length=64), nullable=False),
        sa.Column("nominal_vram_gb", sa.Integer(), nullable=True),
        sa.Column("compute_capacity", sa.String(length=64), nullable=True),
        sa.Column("is_simulated", sa.Boolean(), nullable=False),
        sa.Column("is_present", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_gpu_devices_mode"),
        sa.CheckConstraint(
            "status IN ('available', 'reserved', 'in_use', 'offline')",
            name="ck_gpu_devices_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("device_uuid"),
    )
    op.create_index("ix_gpu_devices_device_uuid", "gpu_devices", ["device_uuid"], unique=True)
    op.create_index("ix_gpu_devices_mode", "gpu_devices", ["mode"], unique=False)
    op.create_index("ix_gpu_devices_physical_gpu_uuid", "gpu_devices", ["physical_gpu_uuid"], unique=False)
    op.create_index("ix_gpu_devices_profile_name", "gpu_devices", ["profile_name"], unique=False)

    op.create_table(
        "assignments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("profile_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assigned_by_id", sa.Uuid(), nullable=True),
        sa.Column("revoked_by_id", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_assignments_mode"),
        sa.CheckConstraint("status IN ('active', 'revoked', 'expired')", name="ck_assignments_status"),
        sa.ForeignKeyConstraint(["assigned_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["revoked_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["student_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_assignments_expires_at", "assignments", ["expires_at"], unique=False)
    op.create_index("ix_assignments_student_id", "assignments", ["student_id"], unique=False)
    op.create_index(
        "uq_one_active_assignment_per_student",
        "assignments",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "workspace_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.Uuid(), nullable=False),
        sa.Column("exclusive_group_key", sa.String(length=128), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("stop_reason", sa.String(length=64), nullable=True),
        sa.Column("workspace_url", sa.String(length=512), nullable=True),
        sa.Column("container_id", sa.String(length=128), nullable=True),
        sa.Column("container_name", sa.String(length=128), nullable=True),
        sa.Column("volume_name", sa.String(length=128), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("running_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_sessions_mode"),
        sa.CheckConstraint(
            "status IN ('pending', 'starting', 'running', 'stopping', 'stopped', 'revoked', 'expired', 'failed')",
            name="ck_sessions_status",
        ),
        sa.ForeignKeyConstraint(["assignment_id"], ["assignments.id"]),
        sa.ForeignKeyConstraint(["device_id"], ["gpu_devices.id"]),
        sa.ForeignKeyConstraint(["student_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_workspace_sessions_assignment_id", "workspace_sessions", ["assignment_id"], unique=False)
    op.create_index("ix_workspace_sessions_device_id", "workspace_sessions", ["device_id"], unique=False)
    op.create_index("ix_workspace_sessions_student_id", "workspace_sessions", ["student_id"], unique=False)
    op.create_index(
        "uq_active_session_per_student",
        "workspace_sessions",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'starting', 'running', 'stopping')"),
    )
    op.create_index(
        "uq_active_session_per_device",
        "workspace_sessions",
        ["device_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'starting', 'running', 'stopping')"),
    )
    op.create_index(
        "uq_active_session_exclusive_group",
        "workspace_sessions",
        ["exclusive_group_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'starting', 'running', 'stopping')"),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_username", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("target_label", sa.String(length=255), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"], unique=False)
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("uq_active_session_exclusive_group", table_name="workspace_sessions")
    op.drop_index("uq_active_session_per_device", table_name="workspace_sessions")
    op.drop_index("uq_active_session_per_student", table_name="workspace_sessions")
    op.drop_index("ix_workspace_sessions_student_id", table_name="workspace_sessions")
    op.drop_index("ix_workspace_sessions_device_id", table_name="workspace_sessions")
    op.drop_index("ix_workspace_sessions_assignment_id", table_name="workspace_sessions")
    op.drop_table("workspace_sessions")

    op.drop_index("uq_one_active_assignment_per_student", table_name="assignments")
    op.drop_index("ix_assignments_student_id", table_name="assignments")
    op.drop_index("ix_assignments_expires_at", table_name="assignments")
    op.drop_table("assignments")

    op.drop_index("ix_gpu_devices_profile_name", table_name="gpu_devices")
    op.drop_index("ix_gpu_devices_physical_gpu_uuid", table_name="gpu_devices")
    op.drop_index("ix_gpu_devices_mode", table_name="gpu_devices")
    op.drop_index("ix_gpu_devices_device_uuid", table_name="gpu_devices")
    op.drop_table("gpu_devices")

    op.drop_index("ix_users_username", table_name="users")
    op.drop_index("ix_users_keycloak_sub", table_name="users")
    op.drop_table("users")
