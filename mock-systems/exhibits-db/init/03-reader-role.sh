#!/usr/bin/env bash
# Creates the assistant's database role: read-only, short statement timeout, and SELECT on
# the safe columns only. Even a faulty query cannot read insurance values or lender contacts.
# The password comes from a Docker secret; psql reads it itself, so it never appears in a
# process list or in the SQL history.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\set reader_password `cat /run/secrets/existing_sql_reader_password`

CREATE ROLE assistant_reader LOGIN PASSWORD :'reader_password';
ALTER ROLE assistant_reader SET default_transaction_read_only = on;
ALTER ROLE assistant_reader SET statement_timeout = '5s';

REVOKE CONNECT ON DATABASE collections FROM PUBLIC;
GRANT CONNECT ON DATABASE collections TO assistant_reader;
GRANT USAGE ON SCHEMA collections TO assistant_reader;

GRANT SELECT ON collections.venues TO assistant_reader;
GRANT SELECT (
    id, venue_id, title, artist, object_type, materials, year_created,
    height_cm, width_cm, depth_cm, weight_kg,
    temp_min_c, temp_max_c, rh_min_pct, rh_max_pct, lux_max,
    handling_notes, updated_at
) ON collections.exhibits TO assistant_reader;
SQL
