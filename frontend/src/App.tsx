import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, CampusApiClient } from "./api/client";
import {
  handleOidcCallbackIfPresent,
  loadStoredTokens,
  logoutRedirect,
  refreshTokenIfNeeded,
  startLoginRedirect,
} from "./auth/oidc";
import type { OidcConfig } from "./auth/oidc";
import { AdminDashboard } from "./components/AdminDashboard";
import { ModeBanner } from "./components/ModeBanner";
import { StudentDashboard } from "./components/StudentDashboard";
import type { CurrentUser, SystemInfo } from "./types";

export function App() {
  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [bootLoading, setBootLoading] = useState(true);
  const [authError, setAuthError] = useState<string | null>(null);

  const oidcConfig: OidcConfig | null = useMemo(() => {
    if (!systemInfo) return null;
    return {
      authority: systemInfo.oidc_authority,
      clientId: systemInfo.oidc_client_id,
    };
  }, [systemInfo]);

  const getAccessToken = useCallback(async () => {
    if (!oidcConfig) return null;
    return refreshTokenIfNeeded(oidcConfig);
  }, [oidcConfig]);

  const api = useMemo(() => new CampusApiClient(getAccessToken), [getAccessToken]);

  useEffect(() => {
    let active = true;

    async function bootstrap() {
      try {
        const baseApi = new CampusApiClient(async () => null);
        const info = await baseApi.getSystemInfo();
        if (!active) return;
        setSystemInfo(info);

        const cfg: OidcConfig = {
          authority: info.oidc_authority,
          clientId: info.oidc_client_id,
        };

        await handleOidcCallbackIfPresent(cfg);

        const stored = loadStoredTokens();
        if (stored) {
          const token = await refreshTokenIfNeeded(cfg);
          if (token) {
            const authedApi = new CampusApiClient(async () => refreshTokenIfNeeded(cfg));
            const me = await authedApi.getMe();
            if (active) setUser(me);
          }
        }
      } catch (err) {
        if (active) {
          setAuthError(
            err instanceof ApiError || err instanceof Error
              ? err.message
              : "Failed to initialize Campus GPU Lab."
          );
        }
      } finally {
        if (active) setBootLoading(false);
      }
    }

    void bootstrap();
    return () => {
      active = false;
    };
  }, []);

  async function handleSignIn() {
    if (!oidcConfig) return;
    setAuthError(null);
    await startLoginRedirect(oidcConfig);
  }

  function handleSignOut() {
    if (!oidcConfig) return;
    setUser(null);
    logoutRedirect(oidcConfig);
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-group">
          <h1 className="brand-title">Campus GPU Lab</h1>
          {systemInfo && (
            <span className="badge badge-muted">{systemInfo.mode_label}</span>
          )}
        </div>
        {user && (
          <div className="user-controls">
            <span>
              {user.full_name} (<strong>{user.username}</strong>)
            </span>
            <span className="badge badge-info">{user.role}</span>
            <button type="button" className="btn btn-secondary btn-sm" onClick={handleSignOut}>
              Sign out
            </button>
          </div>
        )}
      </header>

      {systemInfo && <ModeBanner systemInfo={systemInfo} />}

      <main className="container">
        {authError && (
          <div className="alert alert-error" role="alert">
            {authError}
          </div>
        )}

        {bootLoading ? (
          <div className="card">
            <div className="empty-state">Initializing Campus GPU Lab...</div>
          </div>
        ) : !user ? (
          <div className="card login-box">
            <h2 className="card-title" style={{ marginBottom: "0.5rem" }}>
              Sign in to Campus GPU Lab
            </h2>
            <p style={{ color: "#475569", marginBottom: "1.25rem" }}>
              Use your campus username and password to manage GPU access or launch your private JupyterLab workspace.
            </p>
            <button
              type="button"
              className="btn btn-primary"
              disabled={!oidcConfig}
              onClick={() => void handleSignIn()}
            >
              Sign in with Campus Account
            </button>
          </div>
        ) : user.role === "admin" && systemInfo ? (
          <AdminDashboard api={api} systemInfo={systemInfo} />
        ) : (
          <StudentDashboard api={api} />
        )}
      </main>
    </div>
  );
}

export default App;
