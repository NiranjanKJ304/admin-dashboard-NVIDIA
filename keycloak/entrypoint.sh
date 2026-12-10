#!/bin/bash
set -euo pipefail

mkdir -p /opt/keycloak/data/import

python_escape_fallback() {
  local tpl="/opt/campus/realm-export.json.tpl"
  local out="/opt/keycloak/data/import/realm-export.json"
  awk '
    {
      gsub(/__PUBLIC_BASE_URL__/, ENVIRON["PUBLIC_BASE_URL"]);
      gsub(/__KEYCLOAK_REALM__/, ENVIRON["KEYCLOAK_REALM"]);
      gsub(/__KEYCLOAK_SPA_CLIENT_ID__/, ENVIRON["KEYCLOAK_SPA_CLIENT_ID"]);
      gsub(/__KEYCLOAK_JUPYTERHUB_CLIENT_ID__/, ENVIRON["KEYCLOAK_JUPYTERHUB_CLIENT_ID"]);
      gsub(/__KEYCLOAK_JUPYTERHUB_CLIENT_SECRET__/, ENVIRON["KEYCLOAK_JUPYTERHUB_CLIENT_SECRET"]);
      gsub(/__KEYCLOAK_BACKEND_CLIENT_ID__/, ENVIRON["KEYCLOAK_BACKEND_CLIENT_ID"]);
      gsub(/__KEYCLOAK_BACKEND_CLIENT_SECRET__/, ENVIRON["KEYCLOAK_BACKEND_CLIENT_SECRET"]);
      print
    }
  ' "$tpl" > "$out"
}

python_escape_fallback
exec /opt/keycloak/bin/kc.sh start --import-realm
