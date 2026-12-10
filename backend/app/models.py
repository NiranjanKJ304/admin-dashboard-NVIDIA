from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

ACTIVE_SESSION_STATUSES = ("pending", "starting", "running", "stopping")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'student')", name="ck_users_role"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    keycloak_sub: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="student")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class GPUDevice(Base):
    __tablename__ = "gpu_devices"
    __table_args__ = (
        CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_gpu_devices_mode"),
        CheckConstraint("status IN ('available', 'reserved', 'in_use', 'offline')", name="ck_gpu_devices_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    host: Mapped[str] = mapped_column(String(128), nullable=False)
    device_type: Mapped[str] = mapped_column(String(128), nullable=False)
    device_uuid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    physical_gpu_uuid: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    gpu_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mig_device_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    nominal_vram_gb: Mapped[int | None] = mapped_column(Integer, nullable=True)
    compute_capacity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_present: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="available")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class Assignment(Base):
    __tablename__ = "assignments"
    __table_args__ = (
        CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_assignments_mode"),
        CheckConstraint("status IN ('active', 'revoked', 'expired')", name="ck_assignments_status"),
        Index(
            "uq_one_active_assignment_per_student",
            "student_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    profile_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    assigned_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    student: Mapped[User] = relationship("User", foreign_keys=[student_id])
    assigned_by: Mapped[User | None] = relationship("User", foreign_keys=[assigned_by_id])
    revoked_by: Mapped[User | None] = relationship("User", foreign_keys=[revoked_by_id])


class WorkspaceSession(Base):
    __tablename__ = "workspace_sessions"
    __table_args__ = (
        CheckConstraint("mode IN ('SIMULATED', 'SPARK', 'B200_MIG')", name="ck_sessions_mode"),
        CheckConstraint(
            "status IN ('pending', 'starting', 'running', 'stopping', 'stopped', 'revoked', 'expired', 'failed')",
            name="ck_sessions_status",
        ),
        Index(
            "uq_active_session_per_student",
            "student_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'starting', 'running', 'stopping')"),
        ),
        Index(
            "uq_active_session_per_device",
            "device_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'starting', 'running', 'stopping')"),
        ),
        Index(
            "uq_active_session_exclusive_group",
            "exclusive_group_key",
            unique=True,
            postgresql_where=text("status IN ('pending', 'starting', 'running', 'stopping')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    student_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    assignment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("assignments.id"), nullable=False, index=True)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gpu_devices.id"), nullable=False, index=True)
    exclusive_group_key: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    stop_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    workspace_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    container_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    container_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    volume_name: Mapped[str] = mapped_column(String(128), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    running_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    student: Mapped[User] = relationship("User", foreign_keys=[student_id])
    assignment: Mapped[Assignment] = relationship("Assignment", foreign_keys=[assignment_id])
    device: Mapped[GPUDevice] = relationship("GPUDevice", foreign_keys=[device_id])


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    target_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
