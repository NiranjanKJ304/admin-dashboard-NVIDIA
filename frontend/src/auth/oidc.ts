export interface OidcConfig {
  authority: string;
  clientId: string;
}

export interface TokenSet {
  access_token: string;
  refresh_token?: string;
  id_token?: string;
  expires_at: number; // epoch ms
}

const TOKEN_STORAGE_KEY = "campus_gpu_lab_tokens";
const PKCE_STATE_KEY = "campus_gpu_lab_pkce";

function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  bytes.forEach((b) => {
    binary += String.fromCharCode(b);
  });
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomVerifier(length = 64): string {
  const bytes = new Uint8Array(length);
  crypto.getRandomValues(bytes);
  return base64UrlEncode(bytes);
}

async function sha256Challenge(verifier: string): Promise<string> {
  const data = new TextEncoder().encode(verifier);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return base64UrlEncode(new Uint8Array(digest));
}

export function loadStoredTokens(): TokenSet | null {
  try {
    const raw = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as TokenSet;
    if (!parsed.access_token || !parsed.expires_at) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveStoredTokens(tokens: TokenSet | null): void {
  if (!tokens) {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
  } else {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, JSON.stringify(tokens));
  }
}

export async function startLoginRedirect(config: OidcConfig): Promise<void> {
  const state = randomVerifier(24);
  const codeVerifier = randomVerifier(48);
  const codeChallenge = await sha256Challenge(codeVerifier);
  const redirectUri = `${window.location.origin}/`;

  sessionStorage.setItem(
    PKCE_STATE_KEY,
    JSON.stringify({ state, codeVerifier, redirectUri })
  );

  const params = new URLSearchParams({
    client_id: config.clientId,
    redirect_uri: redirectUri,
    response_type: "code",
    scope: "openid profile email",
    state,
    code_challenge: codeChallenge,
    code_challenge_method: "S256",
  });

  window.location.assign(`${config.authority}/protocol/openid-connect/auth?${params.toString()}`);
}

export async function handleOidcCallbackIfPresent(config: OidcConfig): Promise<TokenSet | null> {
  const url = new URL(window.location.href);
  const code = url.searchParams.get("code");
  const returnedState = url.searchParams.get("state");
  const error = url.searchParams.get("error");

  if (error) {
    const desc = url.searchParams.get("error_description") || error;
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error(`Sign-in failed: ${desc}`);
  }

  if (!code) {
    return null;
  }

  const rawPkce = sessionStorage.getItem(PKCE_STATE_KEY);
  sessionStorage.removeItem(PKCE_STATE_KEY);
  if (!rawPkce) {
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error("Login session expired. Please click Sign In again.");
  }

  const pkce = JSON.parse(rawPkce) as {
    state: string;
    codeVerifier: string;
    redirectUri: string;
  };

  if (pkce.state !== returnedState) {
    window.history.replaceState({}, document.title, window.location.pathname);
    throw new Error("Invalid OIDC state parameter. Please try signing in again.");
  }

  const body = new URLSearchParams({
    grant_type: "authorization_code",
    client_id: config.clientId,
    code,
    redirect_uri: pkce.redirectUri,
    code_verifier: pkce.codeVerifier,
  });

  const resp = await fetch(`${config.authority}/protocol/openid-connect/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });

  window.history.replaceState({}, document.title, window.location.pathname);

  if (!resp.ok) {
    const text = await resp.text();
    throw new Error(`Authentication exchange failed (${resp.status}): ${text}`);
  }

  const data = (await resp.json()) as {
    access_token: string;
    refresh_token?: string;
    id_token?: string;
    expires_in: number;
  };

  const tokens: TokenSet = {
    access_token: data.access_token,
    refresh_token: data.refresh_token,
    id_token: data.id_token,
    expires_at: Date.now() + Math.max(30, data.expires_in - 30) * 1000,
  };
  saveStoredTokens(tokens);
  return tokens;
}

export async function refreshTokenIfNeeded(config: OidcConfig): Promise<string | null> {
  const current = loadStoredTokens();
  if (!current) return null;

  if (Date.now() < current.expires_at) {
    return current.access_token;
  }

  if (!current.refresh_token) {
    saveStoredTokens(null);
    return null;
  }

  const body = new URLSearchParams({
    grant_type: "refresh_token",
    client_id: config.clientId,
    refresh_token: current.refresh_token,
  });

  const resp = await fetch(`${config.authority}/protocol/openid-connect/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: body.toString(),
  });

  if (!resp.ok) {
    saveStoredTokens(null);
    return null;
  }

  const data = (await resp.json()) as {
    access_token: string;
    refresh_token?: string;
    id_token?: string;
    expires_in: number;
  };

  const updated: TokenSet = {
    access_token: data.access_token,
    refresh_token: data.refresh_token ?? current.refresh_token,
    id_token: data.id_token ?? current.id_token,
    expires_at: Date.now() + Math.max(30, data.expires_in - 30) * 1000,
  };
  saveStoredTokens(updated);
  return updated.access_token;
}

export function logoutRedirect(config: OidcConfig): void {
  const tokens = loadStoredTokens();
  saveStoredTokens(null);
  const params = new URLSearchParams({
    post_logout_redirect_uri: `${window.location.origin}/`,
    client_id: config.clientId,
  });
  if (tokens?.id_token) {
    params.set("id_token_hint", tokens.id_token);
  }
  window.location.assign(`${config.authority}/protocol/openid-connect/logout?${params.toString()}`);
}
