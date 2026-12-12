from __future__ import annotations

import os

from oauthenticator.generic import GenericOAuthenticator

from campus_spawner import CampusGPULabSpawner

c = get_config()  # noqa: F821

PUBLIC_BASE_URL = os.environ["PUBLIC_BASE_URL"].rstrip("/")
KEYCLOAK_PUBLIC_URL = os.environ["KEYCLOAK_PUBLIC_URL"].rstrip("/")
KEYCLOAK_INTERNAL_URL = os.environ["KEYCLOAK_INTERNAL_URL"].rstrip("/")
KEYCLOAK_REALM = os.environ["KEYCLOAK_REALM"]

c.JupyterHub.bind_url = "http://:8000"
c.JupyterHub.hub_bind_url = "http://0.0.0.0:8081"
c.JupyterHub.hub_connect_ip = "jupyterhub"

# Persist JupyterHub state in PostgreSQL
c.JupyterHub.db_url = os.environ["JUPYTERHUB_DB_URL"]
_crypt_key = bytes.fromhex(os.environ["JUPYTERHUB_CRYPT_KEY"])
c.JupyterHub.cookie_secret = _crypt_key
c.CryptKeeper.keys = [_crypt_key]
c.ConfigurableHTTPProxy.auth_token = os.environ["JUPYTERHUB_CRYPT_KEY"]

# Authenticator: Keycloak OIDC with strict student group/role gating
c.JupyterHub.authenticator_class = GenericOAuthenticator
c.GenericOAuthenticator.auto_login = True
c.GenericOAuthenticator.client_id = os.environ["KEYCLOAK_JUPYTERHUB_CLIENT_ID"]
c.GenericOAuthenticator.client_secret = os.environ["KEYCLOAK_JUPYTERHUB_CLIENT_SECRET"]
c.GenericOAuthenticator.oauth_callback_url = f"{PUBLIC_BASE_URL}/hub/oauth_callback"
c.GenericOAuthenticator.authorize_url = (
    f"{KEYCLOAK_PUBLIC_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/auth"
)
c.GenericOAuthenticator.token_url = (
    f"{KEYCLOAK_INTERNAL_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"
)
c.GenericOAuthenticator.userdata_url = (
    f"{KEYCLOAK_INTERNAL_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/userinfo"
)
c.GenericOAuthenticator.username_claim = "preferred_username"
c.GenericOAuthenticator.scope = ["openid", "profile", "email"]
c.GenericOAuthenticator.enable_auth_state = True
c.GenericOAuthenticator.manage_groups = True
c.GenericOAuthenticator.refresh_pre_spawn = False
c.GenericOAuthenticator.auth_state_groups_key = "oauth_user.roles"
c.GenericOAuthenticator.allowed_groups = ["student"]
c.GenericOAuthenticator.logout_redirect_url = f"{PUBLIC_BASE_URL}/"

# Trusted Spawner: enforces server-side reservation & hardware device attachment
c.JupyterHub.spawner_class = CampusGPULabSpawner
c.DockerSpawner.network_name = os.environ.get("DOCKER_NETWORK_NAME", "campus-gpu-lab_internal")
c.DockerSpawner.use_internal_ip = True
c.DockerSpawner.prefix = "campus-gpu"
c.DockerSpawner.cmd = ["jupyterhub-singleuser"]
c.Spawner.default_url = "/lab"
c.Spawner.start_timeout = 120
c.Spawner.http_timeout = 60
# Never allow arbitrary user options form (empty string disables options form in JupyterHub 5)
c.Spawner.options_form = ""

# FastAPI service token for starting/stopping student workspaces (no cross-user server access for students)
c.JupyterHub.services = [
    {
        "name": "campus-backend",
        "api_token": os.environ["JUPYTERHUB_SERVICE_API_TOKEN"],
    }
]
c.JupyterHub.load_roles = [
    {
        "name": "campus-backend-role",
        "services": ["campus-backend"],
        "scopes": ["admin:users", "admin:servers", "list:users", "read:users", "servers"],
    }
]

c.JupyterHub.cleanup_servers = False
