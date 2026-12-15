#!/usr/bin/env sh
# Create random development secrets in ./secrets (git-ignored), once.
# Containers read them as Docker secrets under /run/secrets; nothing secret is
# ever written to the repository, to images or to environment files.
set -eu

root_dir="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
secrets_dir="$root_dir/secrets"

mkdir -p "$secrets_dir"
chmod 700 "$secrets_dir"

# create <name> <random bytes>
create() {
  file="$secrets_dir/$1"
  if [ ! -s "$file" ]; then
    openssl rand -hex "$2" | tr -d '\n' > "$file"
    # Readable inside containers that run as a different user; the directory stays private.
    chmod 644 "$file"
    echo "created secrets/$1"
  fi
}

create app_database_password 32
# Master key that seals the SSO tokens kept in server-side sessions, and the login cookie.
create app_session_key 32
# Master key that seals the values masking removes from documents (ADR-0019).
create app_document_key 32
create keycloak_admin_password 32
create keycloak_web_client_secret 32
create keycloak_ingestion_client_secret 32
create existing_sql_admin_password 32
create existing_sql_reader_password 32
# Shared password of the synthetic demo users (anna, bohdan, claire, admin); short enough to type.
create demo_user_password 8

# The model provider's key (ADR-0016) is yours to add: an empty file keeps the simulated model.
if [ ! -e "$secrets_dir/llm_api_key" ]; then
  : > "$secrets_dir/llm_api_key"
  chmod 644 "$secrets_dir/llm_api_key"
  echo "created secrets/llm_api_key (empty: the simulated model answers)"
fi

# Headers of the optional telemetry export (ADR-0025), such as its API key; also yours to add.
if [ ! -e "$secrets_dir/telemetry_headers" ]; then
  : > "$secrets_dir/telemetry_headers"
  chmod 644 "$secrets_dir/telemetry_headers"
  echo "created secrets/telemetry_headers (empty: nothing is exported unless .env sets an endpoint)"
fi
