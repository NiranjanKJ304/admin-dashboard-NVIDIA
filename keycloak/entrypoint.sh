#!/bin/bash
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true

mkdir -p /opt/keycloak/data/import

tpl="/opt/campus/realm-export.json.tpl"
out="/opt/keycloak/data/import/realm-export.json"

: > "$out"
while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line//__PUBLIC_BASE_URL__/${PUBLIC_BASE_URL}}"
  line="${line//__KEYCLOAK_REALM__/${KEYCLOAK_REALM}}"
  line="${line//__KEYCLOAK_SPA_CLIENT_ID__/${KEYCLOAK_SPA_CLIENT_ID}}"
  line="${line//__KEYCLOAK_JUPYTERHUB_CLIENT_ID__/${KEYCLOAK_JUPYTERHUB_CLIENT_ID}}"
  line="${line//__KEYCLOAK_JUPYTERHUB_CLIENT_SECRET__/${KEYCLOAK_JUPYTERHUB_CLIENT_SECRET}}"
  line="${line//__KEYCLOAK_BACKEND_CLIENT_ID__/${KEYCLOAK_BACKEND_CLIENT_ID}}"
  line="${line//__KEYCLOAK_BACKEND_CLIENT_SECRET__/${KEYCLOAK_BACKEND_CLIENT_SECRET}}"
  printf '%s\n' "$line" >> "$out"
done < "$tpl"

exec /opt/keycloak/bin/kc.sh start --import-realm
