#!/usr/bin/env bash
#
# Load the OncoSplice Agent PostgreSQL dump into a local database.
#
# Usage:
#   ./db/load_db.sh                     # default: creates oncosplice_db on localhost
#   DB_NAME=foo ./db/load_db.sh         # override target db
#   PGUSER=postgres ./db/load_db.sh     # override user
#
# The dump (oncocasen_2026.sql) is ~11 GB of plain SQL. Loading typically
# takes 30–90 minutes on a modern Mac depending on disk speed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DUMP_FILE="${DUMP_FILE:-$PROJECT_ROOT/oncocasen_2026.sql}"

DB_NAME="${DB_NAME:-oncosplice_db}"
PGHOST="${PGHOST:-localhost}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-$USER}"

if [ ! -f "$DUMP_FILE" ]; then
    echo "ERROR: dump file not found at $DUMP_FILE" >&2
    exit 1
fi

echo "Target: postgres://$PGUSER@$PGHOST:$PGPORT/$DB_NAME"
echo "Dump:   $DUMP_FILE"

echo "--> Dropping existing database if present..."
psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres \
    -c "DROP DATABASE IF EXISTS $DB_NAME;"

echo "--> Creating database..."
psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres \
    -c "CREATE DATABASE $DB_NAME;"

# The upstream dump assigns ownership to role "haym4b" (Stuart's DB user).
# Create it locally as a harmless no-login role so ALTER TABLE ... OWNER TO
# statements succeed without having to edit the dump.
echo "--> Ensuring upstream owner role exists..."
psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'haym4b') THEN
        CREATE ROLE haym4b NOSUPERUSER NOINHERIT NOLOGIN;
    END IF;
END
\$\$;
SQL

echo "--> Loading dump (this can take 30–90 minutes)..."
time psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$DB_NAME" \
    -v ON_ERROR_STOP=1 \
    -f "$DUMP_FILE"

echo "--> Running ANALYZE..."
psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$DB_NAME" -c "ANALYZE;"

echo "--> Done. Now build indices:"
echo "    psql -d $DB_NAME -f $SCRIPT_DIR/build_indices.sql"
