import { useCallback, useEffect, useState } from "react";
import { ApiError, CampusApiClient } from "../api/client";
import type { StudentDashboardData } from "../types";

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString();
}

export function StudentDashboard({ api }: { api: CampusApiClient }) {
  const [data, setData] = useState<StudentDashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionBusy, setActionBusy] = useState<"launch" | "stop" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadDashboard = useCallback(async () => {
    try {
      const next = await api.getStudentDashboard();
      setData(next);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load your GPU workspace status.");
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  // Poll rapidly while starting or stopping; slower otherwise
  useEffect(() => {
    const status = data?.session?.status;
    const intervalMs =
      status && ["pending", "starting", "stopping"].includes(status) ? 2000 : 8000;
    const timer = window.setInterval(() => {
      void loadDashboard();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [data?.session?.status, loadDashboard]);

  async function handleLaunch() {
    setError(null);
    setNotice(null);
    setActionBusy("launch");
    try {
      const res = await api.launchWorkspace();
      await loadDashboard();
      if (res.session.status === "running" && res.workspace_url) {
        setNotice("Workspace is running. Opening JupyterLab...");
        window.open(res.workspace_url, "_blank", "noopener,noreferrer");
      } else {
        setNotice("Workspace launch initiated. Once running, click Open JupyterLab.");
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to launch JupyterLab workspace.");
      await loadDashboard();
    } finally {
      setActionBusy(null);
    }
  }

  async function handleStop() {
    setError(null);
    setNotice(null);
    setActionBusy("stop");
    try {
      await api.stopMyWorkspace();
      setNotice("Workspace stop initiated. Saved files in /home/jovyan/work remain preserved.");
      await loadDashboard();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to stop workspace.");
      await loadDashboard();
    } finally {
      setActionBusy(null);
    }
  }

  if (loading) {
    return (
      <div className="card">
        <div className="empty-state">Loading your GPU assignment and workspace status...</div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="card">
        <div className="alert alert-error">{error || "Unable to load student workspace data."}</div>
        <button type="button" className="btn btn-secondary" onClick={() => void loadDashboard()}>
          Retry
        </button>
      </div>
    );
  }

  const { assignment, session } = data;
  const isRunning = session?.status === "running";
  const isTransitioning =
    session?.status === "pending" ||
    session?.status === "starting" ||
    session?.status === "stopping";

  const alertClass =
    data.availability_status === "ready"
      ? "alert alert-ok"
      : data.availability_status === "busy"
        ? "alert alert-warn"
        : "alert alert-error";

  return (
    <div>
      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert alert-info" role="status">
          {notice}
        </div>
      )}

      <div className={alertClass} role="status">
        <strong>Status:</strong> {data.status_message}
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">My GPU Assignment</h2>
            {data.is_simulation && <span className="badge badge-warn">Simulation</span>}
          </div>

          {!assignment ? (
            <div className="empty-state">
              No GPU assignment has been granted to <strong>{data.student.username}</strong> yet.
            </div>
          ) : (
            <div className="kv-list">
              <div className="kv-item">
                <div className="kv-label">Profile</div>
                <div className="kv-value">{assignment.profile_name}</div>
              </div>
              <div className="kv-item">
                <div className="kv-label">Compute Capacity</div>
                <div className="kv-value">{assignment.compute_capacity || "—"}</div>
              </div>
              <div className="kv-item">
                <div className="kv-label">Nominal VRAM</div>
                <div className="kv-value">
                  {assignment.nominal_vram_gb !== null
                    ? `${assignment.nominal_vram_gb} GB`
                    : "N/A (Unified)"}
                </div>
              </div>
              <div className="kv-item">
                <div className="kv-label">Assignment Status</div>
                <div className="kv-value">{assignment.status}</div>
              </div>
              <div className="kv-item">
                <div className="kv-label">Expires</div>
                <div className="kv-value">{formatDateTime(assignment.expires_at)}</div>
              </div>
            </div>
          )}
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">My JupyterLab Workspace</h2>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => void loadDashboard()}
            >
              Refresh
            </button>
          </div>

          <div className="kv-list" style={{ marginBottom: "1rem" }}>
            <div className="kv-item">
              <div className="kv-label">Session Status</div>
              <div className="kv-value">{session ? session.status : "Not started"}</div>
            </div>
            <div className="kv-item">
              <div className="kv-label">Reserved Device</div>
              <div className="kv-value mono">{session ? session.device_uuid : "—"}</div>
            </div>
            <div className="kv-item">
              <div className="kv-label">Started At</div>
              <div className="kv-value">{formatDateTime(session?.started_at)}</div>
            </div>
          </div>

          {session?.status === "failed" && session.error_message && (
            <div className="alert alert-error">
              Launch error: {session.error_message}
            </div>
          )}

          <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
            {!isRunning && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={!data.can_launch || actionBusy !== null || isTransitioning}
                onClick={() => void handleLaunch()}
              >
                {actionBusy === "launch" || session?.status === "starting" || session?.status === "pending"
                  ? "Starting JupyterLab..."
                  : "Launch JupyterLab"}
              </button>
            )}

            {isRunning && session?.workspace_url && (
              <a
                className="btn btn-primary"
                href={session.workspace_url}
                target="_blank"
                rel="noopener noreferrer"
              >
                Open JupyterLab
              </a>
            )}

            {data.can_stop && (
              <button
                type="button"
                className="btn btn-danger"
                disabled={actionBusy !== null}
                onClick={() => void handleStop()}
              >
                {actionBusy === "stop" ? "Stopping..." : "Stop Workspace"}
              </button>
            )}
          </div>

          <p style={{ marginTop: "1rem", marginBottom: 0, fontSize: "0.84rem", color: "#475569" }}>
            Your notebooks and terminal files in <code className="mono">/home/jovyan/work</code> are saved in a private persistent volume across workspace stops and restarts.
          </p>
        </div>
      </div>
    </div>
  );
}
