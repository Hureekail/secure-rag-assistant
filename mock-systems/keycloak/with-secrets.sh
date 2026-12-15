#!/usr/bin/env bash
# Exports Docker secrets as the environment variables that Keycloak's admin bootstrap and the
# realm import placeholders (${...} in exhibitions-realm.json) read, then starts Keycloak.
# Secret values never appear in compose.yaml, in the image or in `docker inspect`.
set -euo pipefail

secret() {
  local value
  value="$(< "/run/secrets/$1")"
  printf '%s' "$value"
}

KC_BOOTSTRAP_ADMIN_PASSWORD="$(secret keycloak_admin_password)"
DEMO_USER_PASSWORD="$(secret demo_user_password)"
ASSISTANT_WEB_CLIENT_SECRET="$(secret keycloak_web_client_secret)"
ASSISTANT_INGESTION_CLIENT_SECRET="$(secret keycloak_ingestion_client_secret)"
export KC_BOOTSTRAP_ADMIN_PASSWORD DEMO_USER_PASSWORD ASSISTANT_WEB_CLIENT_SECRET \
  ASSISTANT_INGESTION_CLIENT_SECRET

exec /opt/keycloak/bin/kc.sh "$@"
