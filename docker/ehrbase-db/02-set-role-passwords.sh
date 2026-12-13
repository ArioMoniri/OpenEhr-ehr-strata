#!/bin/sh
# Runs once, after 01-createdb.sql, when the data volume is first initialised.
# Replaces the role passwords hard-coded in EHRbase's createdb.sql with the ones
# compose.yaml passes to this container and to EHRbase, so the two always agree.
# The Compose defaults are for local development only.
set -eu

psql -v ON_ERROR_STOP=1 --no-psqlrc --username "$POSTGRES_USER" --dbname postgres \
    -v admin_password="$EHRBASE_DB_ADMIN_PASSWORD" \
    -v restricted_password="$EHRBASE_DB_PASSWORD" <<'SQL'
ALTER ROLE ehrbase PASSWORD :'admin_password';
ALTER ROLE ehrbase_restricted PASSWORD :'restricted_password';
SQL
