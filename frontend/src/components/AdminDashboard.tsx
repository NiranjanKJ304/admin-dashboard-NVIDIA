import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, CampusApiClient } from "../api/client";
import type {
  AssignmentRecord,
  AuditLogRecord,
  GPUDevice,
  GPUProfileSummary,
  SessionRecord,
  StudentRecord,
  SystemInfo,
} from "../types";

type AdminTab = "students" | "inventory" | "assignments" | "sessions" | "audit";

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString();
}

function formatVram(vramGb: number | null | undefined): string {
  return vramGb !== null && vramGb !== undefined ? `${vramGb} GB` : "N/A (Unified)";
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "available":
    case "active":
    case "running":
      return "badge badge-ok";
    case "reserved":
    case "pending":
    case "starting":
    case "stopping":
      return "badge badge-warn";
    case "in_use":
      return "badge badge-info";
    case "offline":
    case "revoked":
    case "expired":
    case "failed":
      return "badge badge-danger";
    default:
      return "badge badge-muted";
  }
}

export function AdminDashboard({
  api,
  systemInfo,
}: {
  api: CampusApiClient;
  systemInfo: SystemInfo;
}) {
  const [tab, setTab] = useState<AdminTab>("students");
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [students, setStudents] = useState<StudentRecord[]>([]);
  const [inventory, setInventory] = useState<GPUDevice[]>([]);
  const [profiles, setProfiles] = useState<GPUProfileSummary[]>([]);
  const [assignments, setAssignments] = useState<AssignmentRecord[]>([]);
  const [sessions, setSessions] = useState<SessionRecord[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogRecord[]>([]);

  // Create student form
  const [newUsername, setNewUsername] = useState("");
  const [newFullName, setNewFullName] = useState("");
  const [newEmail, setNewEmail] = useState("");
  const [newTempPassword, setNewTempPassword] = useState("");

  // Create assignment form
  const [assignStudentId, setAssignStudentId] = useState("");
  const [assignProfileName, setAssignProfileName] = useState("");
  const [assignDurationHours, setAssignDurationHours] = useState("4");
  const [assignCustomExpiry, setAssignCustomExpiry] = useState("");
  const [assignNotes, setAssignNotes] = useState("");

  const loadAll = useCallback(
    async (refreshInventory = false) => {
      setError(null);
      try {
        const [st, inv, prof, asg, sess, logs] = await Promise.all([
          api.listStudents(),
          api.listInventory(refreshInventory),
          api.listProfiles(),
          api.listAssignments(),
          api.listSessions(),
          api.listAuditLogs(),
        ]);
        setStudents(st);
        setInventory(inv);
        setProfiles(prof);
        setAssignments(asg);
        setSessions(sess);
        setAuditLogs(logs);

        if (!assignStudentId && st.length > 0) {
          const firstEnabled = st.find((s) => s.is_enabled && !s.active_assignment_id) || st[0];
          setAssignStudentId(firstEnabled.id);
        }
        if (!assignProfileName && prof.length > 0) {
          setAssignProfileName(prof[0].profile_name);
        }
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Failed to load admin data.");
      } finally {
        setLoading(false);
      }
    },
    [api, assignProfileName, assignStudentId]
  );

  useEffect(() => {
    void loadAll(true);
  }, [loadAll]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void loadAll(false);
    }, 6000);
    return () => window.clearInterval(timer);
  }, [loadAll]);

  async function handleCreateStudent(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusyAction("create-student");
    try {
      const created = await api.createStudent({
        username: newUsername.trim(),
        full_name: newFullName.trim(),
        email: newEmail.trim() || undefined,
        temporary_password: newTempPassword,
      });
      setNewUsername("");
      setNewFullName("");
      setNewEmail("");
      setNewTempPassword("");
      setNotice(
        `Created student '${created.username}'. They must change their temporary password on first sign-in.`
      );
      await loadAll(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create student.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleToggleStudent(student: StudentRecord) {
    setError(null);
    setNotice(null);
    setBusyAction(`toggle-${student.id}`);
    try {
      if (student.is_enabled) {
        await api.disableStudent(student.id);
        setNotice(`Disabled '${student.username}' and stopped any active workspace.`);
      } else {
        await api.enableStudent(student.id);
        setNotice(`Enabled '${student.username}'.`);
      }
      await loadAll(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to update student account.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleCreateAssignment(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusyAction("create-assignment");
    try {
      const payload: {
        student_id: string;
        profile_name: string;
        duration_hours?: number;
        expires_at?: string;
        notes?: string;
      } = {
        student_id: assignStudentId,
        profile_name: assignProfileName,
        notes: assignNotes.trim() || undefined,
      };
      if (assignCustomExpiry) {
        payload.expires_at = new Date(assignCustomExpiry).toISOString();
      } else {
        payload.duration_hours = Number(assignDurationHours) || 4;
      }
      const created = await api.createAssignment(payload);
      setAssignNotes("");
      setNotice(
        `Assigned '${created.profile_name}' to '${created.student_username}' until ${formatDateTime(created.expires_at)}.`
      );
      await loadAll(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to create assignment.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRevokeAssignment(assignmentId: string) {
    setError(null);
    setNotice(null);
    setBusyAction(`revoke-${assignmentId}`);
    try {
      await api.revokeAssignment(assignmentId);
      setNotice("Assignment revoked and any running workspace is stopping.");
      await loadAll(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to revoke assignment.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleStopSession(sessionId: string) {
    setError(null);
    setNotice(null);
    setBusyAction(`stop-${sessionId}`);
    try {
      await api.stopSession(sessionId);
      setNotice("Workspace stop initiated. Device remains reserved until container exit.");
      await loadAll(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to stop session.");
    } finally {
      setBusyAction(null);
    }
  }

  const enabledStudents = students.filter((s) => s.is_enabled);
  const selectedProfile = profiles.find((p) => p.profile_name === assignProfileName);

  return (
    <div>
      <div className="tabs" role="tablist" aria-label="Administrator sections">
        <button
          type="button"
          className={`tab-btn ${tab === "students" ? "active" : ""}`}
          onClick={() => setTab("students")}
        >
          Students ({students.length})
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "inventory" ? "active" : ""}`}
          onClick={() => setTab("inventory")}
        >
          GPU Inventory ({inventory.length})
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "assignments" ? "active" : ""}`}
          onClick={() => setTab("assignments")}
        >
          Assignments ({assignments.filter((a) => a.status === "active").length} active)
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "sessions" ? "active" : ""}`}
          onClick={() => setTab("sessions")}
        >
          Sessions ({sessions.filter((s) => ["pending", "starting", "running", "stopping"].includes(s.status)).length} active)
        </button>
        <button
          type="button"
          className={`tab-btn ${tab === "audit" ? "active" : ""}`}
          onClick={() => setTab("audit")}
        >
          Audit Log
        </button>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert alert-ok" role="status">
          {notice}
        </div>
      )}

      {loading ? (
        <div className="card">
          <div className="empty-state">Loading Campus GPU Lab administration data...</div>
        </div>
      ) : (
        <>
          {tab === "students" && (
            <>
              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Create Student Account</h2>
                  <span className="badge badge-info">Keycloak + Temp Password</span>
                </div>
                <form className="form-grid" onSubmit={handleCreateStudent}>
                  <div className="field">
                    <label htmlFor="st-username">Username</label>
                    <input
                      id="st-username"
                      value={newUsername}
                      onChange={(e) => setNewUsername(e.target.value)}
                      placeholder="alice"
                      pattern="^[a-zA-Z0-9._-]+$"
                      required
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="st-fullname">Full Name</label>
                    <input
                      id="st-fullname"
                      value={newFullName}
                      onChange={(e) => setNewFullName(e.target.value)}
                      placeholder="Alice Student"
                      required
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="st-email">Email (optional)</label>
                    <input
                      id="st-email"
                      type="email"
                      value={newEmail}
                      onChange={(e) => setNewEmail(e.target.value)}
                      placeholder="alice@college.edu"
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="st-pw">Temporary Password (min 8 chars)</label>
                    <input
                      id="st-pw"
                      type="password"
                      minLength={8}
                      value={newTempPassword}
                      onChange={(e) => setNewTempPassword(e.target.value)}
                      placeholder="Temporary password"
                      required
                    />
                  </div>
                  <div>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={busyAction === "create-student"}
                    >
                      {busyAction === "create-student" ? "Creating..." : "Create Student"}
                    </button>
                  </div>
                </form>
              </div>

              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Student Accounts</h2>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadAll(false)}>
                    Refresh
                  </button>
                </div>
                {students.length === 0 ? (
                  <div className="empty-state">No student accounts created yet.</div>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Username</th>
                          <th>Full Name</th>
                          <th>Keycloak ID</th>
                          <th>Account</th>
                          <th>Password</th>
                          <th>Active Assignment</th>
                          <th>Session</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {students.map((st) => (
                          <tr key={st.id}>
                            <td>
                              <strong>{st.username}</strong>
                              {st.email && <div className="mono">{st.email}</div>}
                            </td>
                            <td>{st.full_name}</td>
                            <td className="mono">{st.keycloak_sub}</td>
                            <td>
                              <span className={st.is_enabled ? "badge badge-ok" : "badge badge-danger"}>
                                {st.is_enabled ? "Enabled" : "Disabled"}
                              </span>
                            </td>
                            <td>
                              <span className={st.must_change_password ? "badge badge-warn" : "badge badge-muted"}>
                                {st.must_change_password ? "Change at 1st login" : "Set"}
                              </span>
                            </td>
                            <td>
                              {st.active_profile ? (
                                <>
                                  <strong>{st.active_profile}</strong>
                                  <div style={{ fontSize: "0.78rem", color: "#475569" }}>
                                    Expires {formatDateTime(st.active_assignment_expires_at)}
                                  </div>
                                </>
                              ) : (
                                "None"
                              )}
                            </td>
                            <td>
                              {st.active_session_status ? (
                                <span className={statusBadgeClass(st.active_session_status)}>
                                  {st.active_session_status}
                                </span>
                              ) : (
                                "Idle"
                              )}
                            </td>
                            <td>
                              <button
                                type="button"
                                className={`btn btn-sm ${st.is_enabled ? "btn-danger" : "btn-primary"}`}
                                disabled={busyAction === `toggle-${st.id}`}
                                onClick={() => void handleToggleStudent(st)}
                              >
                                {busyAction === `toggle-${st.id}`
                                  ? "Updating..."
                                  : st.is_enabled
                                    ? "Disable"
                                    : "Enable"}
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}

          {tab === "inventory" && (
            <div className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">
                    GPU Inventory ({systemInfo.mode_label})
                  </h2>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => void loadAll(true)}
                >
                  Refresh Discovery
                </button>
              </div>
              {inventory.length === 0 ? (
                <div className="empty-state">
                  No GPUs or MIG instances discovered in {systemInfo.mode_label} mode.
                </div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Host</th>
                        <th>Device Type</th>
                        <th>Profile</th>
                        <th>Nominal VRAM</th>
                        <th>Compute Capacity</th>
                        <th>Device UUID</th>
                        <th>Status</th>
                        <th>Active User</th>
                      </tr>
                    </thead>
                    <tbody>
                      {inventory.map((dev) => (
                        <tr key={dev.id}>
                          <td>{dev.host}</td>
                          <td>
                            {dev.device_type}{" "}
                            {dev.is_simulated && <span className="badge badge-warn">Simulation</span>}
                          </td>
                          <td>
                            <strong>{dev.profile_name}</strong>
                          </td>
                          <td>{formatVram(dev.nominal_vram_gb)}</td>
                          <td>{dev.compute_capacity || "—"}</td>
                          <td className="mono">{dev.device_uuid}</td>
                          <td>
                            <span className={statusBadgeClass(dev.status)}>{dev.status}</span>
                          </td>
                          <td>{dev.active_student_username || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {tab === "assignments" && (
            <>
              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Assign GPU Profile</h2>
                </div>
                {enabledStudents.length === 0 || profiles.length === 0 ? (
                  <div className="empty-state">
                    {enabledStudents.length === 0
                      ? "Create and enable at least one student account first."
                      : "No GPU profiles discovered in the active mode."}
                  </div>
                ) : (
                  <form onSubmit={handleCreateAssignment}>
                    <div className="form-grid">
                      <div className="field">
                        <label htmlFor="asg-student">Student</label>
                        <select
                          id="asg-student"
                          value={assignStudentId}
                          onChange={(e) => setAssignStudentId(e.target.value)}
                          required
                        >
                          {enabledStudents.map((st) => (
                            <option key={st.id} value={st.id}>
                              {st.username} ({st.full_name})
                            </option>
                          ))}
                        </select>
                      </div>

                      <div className="field">
                        <label htmlFor="asg-profile">Profile Type</label>
                        <select
                          id="asg-profile"
                          value={assignProfileName}
                          onChange={(e) => setAssignProfileName(e.target.value)}
                          required
                        >
                          {profiles.map((p) => (
                            <option key={p.profile_name} value={p.profile_name}>
                              {p.profile_name} ({p.available_count}/{p.total_count} free)
                            </option>
                          ))}
                        </select>
                      </div>

                      <div className="field">
                        <label htmlFor="asg-duration">Duration Preset</label>
                        <select
                          id="asg-duration"
                          value={assignDurationHours}
                          onChange={(e) => {
                            setAssignDurationHours(e.target.value);
                            setAssignCustomExpiry("");
                          }}
                          disabled={Boolean(assignCustomExpiry)}
                        >
                          <option value="1">1 hour</option>
                          <option value="2">2 hours</option>
                          <option value="4">4 hours</option>
                          <option value="8">8 hours</option>
                          <option value="24">24 hours</option>
                          <option value="72">72 hours</option>
                        </select>
                      </div>

                      <div className="field">
                        <label htmlFor="asg-expiry">Or Exact Expiry (Local Time)</label>
                        <input
                          id="asg-expiry"
                          type="datetime-local"
                          value={assignCustomExpiry}
                          onChange={(e) => setAssignCustomExpiry(e.target.value)}
                        />
                      </div>

                      <div className="field">
                        <label htmlFor="asg-notes">Notes (optional)</label>
                        <input
                          id="asg-notes"
                          value={assignNotes}
                          onChange={(e) => setAssignNotes(e.target.value)}
                          placeholder="CS-401 lab session"
                        />
                      </div>

                      <div>
                        <button
                          type="submit"
                          className="btn btn-primary"
                          disabled={busyAction === "create-assignment"}
                        >
                          {busyAction === "create-assignment" ? "Assigning..." : "Assign GPU"}
                        </button>
                      </div>
                    </div>

                    {selectedProfile && (
                      <div className="kv-list" style={{ marginTop: "0.9rem" }}>
                        <div className="kv-item">
                          <div className="kv-label">Profile Label</div>
                          <div className="kv-value">
                            {selectedProfile.profile_name}{" "}
                            {selectedProfile.is_simulated && (
                              <span className="badge badge-warn">Simulation</span>
                            )}
                          </div>
                        </div>
                        <div className="kv-item">
                          <div className="kv-label">Compute Capacity</div>
                          <div className="kv-value">{selectedProfile.compute_capacity || "Unknown"}</div>
                        </div>
                        <div className="kv-item">
                          <div className="kv-label">Nominal VRAM</div>
                          <div className="kv-value">{formatVram(selectedProfile.nominal_vram_gb)}</div>
                        </div>
                        <div className="kv-item">
                          <div className="kv-label">Capacity Status</div>
                          <div className="kv-value">
                            {selectedProfile.available_count} available / {selectedProfile.total_count} total
                          </div>
                        </div>
                      </div>
                    )}
                  </form>
                )}
              </div>

              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Assignments</h2>
                </div>
                {assignments.length === 0 ? (
                  <div className="empty-state">No GPU assignments have been issued yet.</div>
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Student</th>
                          <th>Profile Label</th>
                          <th>Compute Capacity</th>
                          <th>Nominal VRAM</th>
                          <th>Expires</th>
                          <th>Status</th>
                          <th>Assigned By</th>
                          <th>Action</th>
                        </tr>
                      </thead>
                      <tbody>
                        {assignments.map((a) => (
                          <tr key={a.id}>
                            <td>
                              <strong>{a.student_username}</strong>
                              <div style={{ fontSize: "0.78rem", color: "#475569" }}>{a.student_full_name}</div>
                            </td>
                            <td>
                              <strong>{a.profile_name}</strong>{" "}
                              {a.is_simulated && <span className="badge badge-warn">Simulation</span>}
                            </td>
                            <td>{a.compute_capacity || "—"}</td>
                            <td>{formatVram(a.nominal_vram_gb)}</td>
                            <td>{formatDateTime(a.expires_at)}</td>
                            <td>
                              <span className={statusBadgeClass(a.status)}>{a.status}</span>
                            </td>
                            <td>{a.assigned_by_username || "—"}</td>
                            <td>
                              {a.status === "active" ? (
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={busyAction === `revoke-${a.id}`}
                                  onClick={() => void handleRevokeAssignment(a.id)}
                                >
                                  {busyAction === `revoke-${a.id}` ? "Revoking..." : "Revoke"}
                                </button>
                              ) : (
                                "—"
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}

          {tab === "sessions" && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">Workspace Sessions</h2>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadAll(false)}>
                  Refresh
                </button>
              </div>
              {sessions.length === 0 ? (
                <div className="empty-state">No workspace sessions recorded yet.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Student</th>
                        <th>Reserved Device UUID</th>
                        <th>Profile</th>
                        <th>Started</th>
                        <th>Status</th>
                        <th>Reason / Error</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sessions.map((s) => {
                        const isActive = ["pending", "starting", "running"].includes(s.status);
                        return (
                          <tr key={s.id}>
                            <td>
                              <strong>{s.student_username}</strong>
                            </td>
                            <td className="mono">{s.device_uuid}</td>
                            <td>
                              {s.profile_name}{" "}
                              {s.is_simulated && <span className="badge badge-warn">Simulation</span>}
                            </td>
                            <td>{formatDateTime(s.started_at)}</td>
                            <td>
                              <span className={statusBadgeClass(s.status)}>{s.status}</span>
                            </td>
                            <td>{s.error_message || s.stop_reason || "—"}</td>
                            <td>
                              <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                                {isActive && (
                                  <button
                                    type="button"
                                    className="btn btn-secondary btn-sm"
                                    disabled={busyAction === `stop-${s.id}`}
                                    onClick={() => void handleStopSession(s.id)}
                                  >
                                    {busyAction === `stop-${s.id}` ? "Stopping..." : "Stop"}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={
                                    busyAction === `revoke-${s.assignment_id}` ||
                                    assignments.find((a) => a.id === s.assignment_id)?.status !== "active"
                                  }
                                  onClick={() => void handleRevokeAssignment(s.assignment_id)}
                                >
                                  Revoke
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {tab === "audit" && (
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">Audit Log</h2>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadAll(false)}>
                  Refresh
                </button>
              </div>
              {auditLogs.length === 0 ? (
                <div className="empty-state">No audit events recorded yet.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Timestamp</th>
                        <th>Actor</th>
                        <th>Action</th>
                        <th>Target</th>
                        <th>Details</th>
                      </tr>
                    </thead>
                    <tbody>
                      {auditLogs.map((log) => (
                        <tr key={log.id}>
                          <td>{formatDateTime(log.created_at)}</td>
                          <td>
                            <strong>{log.actor_username}</strong>
                          </td>
                          <td>
                            <span className="badge badge-muted">{log.action}</span>
                          </td>
                          <td>
                            {log.target_type}: <strong>{log.target_label || log.target_id}</strong>
                          </td>
                          <td className="mono">{JSON.stringify(log.details)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
