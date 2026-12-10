export type GPUMode = "SIMULATED" | "SPARK" | "B200_MIG";

export interface SystemInfo {
  gpu_mode: GPUMode;
  mode_label: string;
  is_simulation: boolean;
  isolation_notice: string;
  oidc_authority: string;
  oidc_realm: string;
  oidc_client_id: string;
}

export interface CurrentUser {
  id: string;
  keycloak_sub: string;
  username: string;
  email: string | null;
  full_name: string;
  role: "admin" | "student";
  is_enabled: boolean;
}

export interface StudentRecord {
  id: string;
  keycloak_sub: string;
  username: string;
  email: string | null;
  full_name: string;
  role: string;
  is_enabled: boolean;
  must_change_password: boolean;
  created_at: string;
  active_assignment_id: string | null;
  active_profile: string | null;
  active_assignment_expires_at: string | null;
  active_session_id: string | null;
  active_session_status: string | null;
}

export interface GPUDevice {
  id: string;
  mode: GPUMode;
  host: string;
  device_type: string;
  device_uuid: string;
  physical_gpu_uuid: string;
  gpu_index: number | null;
  mig_device_index: number | null;
  profile_name: string;
  nominal_vram_gb: number | null;
  compute_capacity: string | null;
  is_simulated: boolean;
  is_present: boolean;
  status: "available" | "reserved" | "in_use" | "offline";
  last_seen_at: string | null;
  active_student_username: string | null;
  active_session_id: string | null;
}

export interface GPUProfileSummary {
  profile_name: string;
  mode: GPUMode;
  device_type: string;
  nominal_vram_gb: number | null;
  compute_capacity: string | null;
  is_simulated: boolean;
  total_count: number;
  available_count: number;
  reserved_count: number;
  in_use_count: number;
  offline_count: number;
}

export interface AssignmentRecord {
  id: string;
  student_id: string;
  student_username: string;
  student_full_name: string;
  mode: GPUMode;
  profile_name: string;
  nominal_vram_gb: number | null;
  compute_capacity: string | null;
  is_simulated: boolean;
  status: "active" | "revoked" | "expired";
  expires_at: string;
  assigned_by_username: string | null;
  revoked_by_username: string | null;
  revoked_at: string | null;
  notes: string | null;
  created_at: string;
}

export interface SessionRecord {
  id: string;
  student_id: string;
  student_username: string;
  student_full_name: string;
  assignment_id: string;
  device_id: string;
  device_uuid: string;
  profile_name: string;
  nominal_vram_gb: number | null;
  compute_capacity: string | null;
  is_simulated: boolean;
  mode: GPUMode;
  status:
    | "pending"
    | "starting"
    | "running"
    | "stopping"
    | "stopped"
    | "revoked"
    | "expired"
    | "failed";
  stop_reason: string | null;
  workspace_url: string | null;
  container_name: string | null;
  volume_name: string;
  error_message: string | null;
  started_at: string;
  running_at: string | null;
  ended_at: string | null;
}

export interface AuditLogRecord {
  id: string;
  actor_id: string | null;
  actor_username: string;
  action: string;
  target_type: string;
  target_id: string;
  target_label: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface StudentDashboardData {
  gpu_mode: GPUMode;
  mode_label: string;
  is_simulation: boolean;
  student: CurrentUser;
  assignment: AssignmentRecord | null;
  session: SessionRecord | null;
  availability_status: "ready" | "busy" | "offline" | "expired" | "disabled" | "none";
  can_launch: boolean;
  can_stop: boolean;
  status_message: string;
}

export interface LaunchResponse {
  session: SessionRecord;
  workspace_url: string;
}
