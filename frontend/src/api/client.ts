import type {
  AssignmentRecord,
  AuditLogRecord,
  CurrentUser,
  GPUDevice,
  GPUProfileSummary,
  LaunchResponse,
  SessionRecord,
  StudentDashboardData,
  StudentRecord,
  SystemInfo,
} from "../types";

export class ApiError extends Error {
  status: number;
  errorCode?: string;

  constructor(message: string, status: number, errorCode?: string) {
    super(message);
    this.status = status;
    this.errorCode = errorCode;
  }
}

async function parseError(resp: Response): Promise<ApiError> {
  try {
    const body = await resp.json();
    const detail = body?.detail;
    if (typeof detail === "string") {
      return new ApiError(detail, resp.status);
    }
    if (detail && typeof detail === "object") {
      return new ApiError(
        detail.message || JSON.stringify(detail),
        resp.status,
        detail.error_code
      );
    }
  } catch {
    // fallback below
  }
  return new ApiError(`Request failed (${resp.status})`, resp.status);
}

export class CampusApiClient {
  private getToken: () => Promise<string | null>;

  constructor(getToken: () => Promise<string | null>) {
    this.getToken = getToken;
  }

  private async request<T>(path: string, init: RequestInit = {}, authRequired = true): Promise<T> {
    const headers = new Headers(init.headers || {});
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    if (authRequired) {
      const token = await this.getToken();
      if (!token) {
        throw new ApiError("Your session has expired. Please sign in again.", 401);
      }
      headers.set("Authorization", `Bearer ${token}`);
    }

    const resp = await fetch(path, { ...init, headers });
    if (!resp.ok) {
      throw await parseError(resp);
    }
    return (await resp.json()) as T;
  }

  getSystemInfo(): Promise<SystemInfo> {
    return this.request<SystemInfo>("/api/system/info", {}, false);
  }

  getMe(): Promise<CurrentUser> {
    return this.request<CurrentUser>("/api/me");
  }

  // Admin endpoints
  listStudents(): Promise<StudentRecord[]> {
    return this.request<StudentRecord[]>("/api/admin/students");
  }

  createStudent(input: {
    username: string;
    full_name: string;
    email?: string;
    temporary_password: string;
  }): Promise<StudentRecord> {
    return this.request<StudentRecord>("/api/admin/students", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  enableStudent(studentId: string): Promise<StudentRecord> {
    return this.request<StudentRecord>(`/api/admin/students/${studentId}/enable`, {
      method: "POST",
    });
  }

  disableStudent(studentId: string): Promise<StudentRecord> {
    return this.request<StudentRecord>(`/api/admin/students/${studentId}/disable`, {
      method: "POST",
    });
  }

  listInventory(refresh = true): Promise<GPUDevice[]> {
    return this.request<GPUDevice[]>(`/api/admin/inventory?refresh=${refresh}`);
  }

  listProfiles(): Promise<GPUProfileSummary[]> {
    return this.request<GPUProfileSummary[]>("/api/admin/profiles");
  }

  listAssignments(): Promise<AssignmentRecord[]> {
    return this.request<AssignmentRecord[]>("/api/admin/assignments");
  }

  createAssignment(input: {
    student_id: string;
    profile_name: string;
    duration_hours?: number;
    expires_at?: string;
    notes?: string;
  }): Promise<AssignmentRecord> {
    return this.request<AssignmentRecord>("/api/admin/assignments", {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  revokeAssignment(assignmentId: string): Promise<AssignmentRecord> {
    return this.request<AssignmentRecord>(`/api/admin/assignments/${assignmentId}/revoke`, {
      method: "POST",
    });
  }

  listSessions(): Promise<SessionRecord[]> {
    return this.request<SessionRecord[]>("/api/admin/sessions");
  }

  stopSession(sessionId: string): Promise<SessionRecord> {
    return this.request<SessionRecord>(`/api/admin/sessions/${sessionId}/stop`, {
      method: "POST",
    });
  }

  listAuditLogs(): Promise<AuditLogRecord[]> {
    return this.request<AuditLogRecord[]>("/api/admin/audit-logs");
  }

  // Student endpoints
  getStudentDashboard(): Promise<StudentDashboardData> {
    return this.request<StudentDashboardData>("/api/student/dashboard");
  }

  launchWorkspace(): Promise<LaunchResponse> {
    return this.request<LaunchResponse>("/api/student/sessions/launch", {
      method: "POST",
    });
  }

  stopMyWorkspace(): Promise<SessionRecord> {
    return this.request<SessionRecord>("/api/student/sessions/stop", {
      method: "POST",
    });
  }
}
