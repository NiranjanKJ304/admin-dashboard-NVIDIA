from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SystemInfoResponse(BaseModel):
    gpu_mode: str
    mode_label: str
    is_simulation: bool
    isolation_notice: str
    oidc_authority: str
    oidc_realm: str
    oidc_client_id: str


class CurrentUserResponse(BaseModel):
    id: uuid.UUID
    keycloak_sub: str
    username: str
    email: str | None
    full_name: str
    role: str
    is_enabled: bool


class StudentCreateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    full_name: str = Field(min_length=1, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    temporary_password: str = Field(min_length=8, max_length=128)


class StudentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    keycloak_sub: str
    username: str
    email: str | None
    full_name: str
    role: str
    is_enabled: bool
    must_change_password: bool
    created_at: datetime
    active_assignment_id: uuid.UUID | None = None
    active_profile: str | None = None
    active_assignment_expires_at: datetime | None = None
    active_session_id: uuid.UUID | None = None
    active_session_status: str | None = None


class GPUDeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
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
    is_present: bool
    status: str
    last_seen_at: datetime | None
    active_student_username: str | None = None
    active_session_id: uuid.UUID | None = None


class GPUProfileSummaryResponse(BaseModel):
    profile_name: str
    mode: str
    device_type: str
    nominal_vram_gb: int | None
    compute_capacity: str | None
    is_simulated: bool
    total_count: int
    available_count: int
    reserved_count: int
    in_use_count: int
    offline_count: int


class AssignmentCreateRequest(BaseModel):
    student_id: uuid.UUID
    profile_name: str = Field(min_length=1, max_length=64)
    expires_at: datetime | None = None
    duration_hours: int | None = Field(default=None, ge=1, le=720)
    notes: str | None = Field(default=None, max_length=500)


class AssignmentResponse(BaseModel):
    id: uuid.UUID
    student_id: uuid.UUID
    student_username: str
    student_full_name: str
    mode: str
    profile_name: str
    nominal_vram_gb: int | None
    compute_capacity: str | None
    is_simulated: bool
    status: str
    expires_at: datetime
    assigned_by_username: str | None
    revoked_by_username: str | None
    revoked_at: datetime | None
    notes: str | None
    created_at: datetime


class SessionResponse(BaseModel):
    id: uuid.UUID
    student_id: uuid.UUID
    student_username: str
    student_full_name: str
    assignment_id: uuid.UUID
    device_id: uuid.UUID
    device_uuid: str
    profile_name: str
    nominal_vram_gb: int | None
    compute_capacity: str | None
    is_simulated: bool
    mode: str
    status: str
    stop_reason: str | None
    workspace_url: str | None
    container_name: str | None
    volume_name: str
    error_message: str | None
    started_at: datetime
    running_at: datetime | None
    ended_at: datetime | None


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_username: str
    action: str
    target_type: str
    target_id: str
    target_label: str | None
    details: dict[str, Any]
    created_at: datetime


class StudentDashboardResponse(BaseModel):
    gpu_mode: str
    mode_label: str
    is_simulation: bool
    student: CurrentUserResponse
    assignment: AssignmentResponse | None
    session: SessionResponse | None
    availability_status: str  # ready | busy | offline | expired | disabled | none
    can_launch: bool
    can_stop: bool
    status_message: str


class LaunchResponse(BaseModel):
    session: SessionResponse
    workspace_url: str


class SpawnerAuthorizeRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    keycloak_sub: str | None = None


class SpawnerAuthorizeResponse(BaseModel):
    authorized: bool
    session_id: uuid.UUID
    student_id: uuid.UUID
    username: str
    gpu_mode: str
    profile_name: str
    device_uuid: str
    attach_gpu: bool
    image: str
    volume_name: str


class SpawnerMarkRunningRequest(BaseModel):
    session_id: uuid.UUID
    container_id: str | None = None
    container_name: str | None = None
    workspace_url: str | None = None


class SpawnerMarkRunningResponse(BaseModel):
    status: str
    should_stop: bool = False


class SpawnerMarkStoppedRequest(BaseModel):
    session_id: uuid.UUID


class SpawnerMarkFailedRequest(BaseModel):
    session_id: uuid.UUID
    error_message: str = Field(min_length=1, max_length=2000)
