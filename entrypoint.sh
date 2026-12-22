#!/bin/sh

# Exit immediately if a command exits with a non-zero status.
set -e

# Install production dependencies
#echo "Installing production dependencies..."
#uv sync --frozen

# Run Django migrations.
echo "Running migrations..."
uv run manage.py migrate

# Seed the canonical Zwift dataset on first deploy only (--if-empty), then give every
# route that has no vELO2 weights yet the bundled file's weights (--missing-only: routes
# that have weights, hand edits included, are left alone). Without that, a route the
# scheduler's sync added after the first seed never got weights, even once the file had
# them. Both are non-fatal (|| echo): seeding must never keep the web server from
# starting. The scheduler keeps the dataset fresh, and admins can re-run either from the
# /routes/ page.
echo "Seeding Zwift route/segment dataset (if empty)..."
uv run manage.py sync_zwift_data --if-empty || echo "warning: zwift_data seed failed (retry via scheduler / Check for updates)"

echo "Loading vELO2 route factor weights for routes without them..."
uv run manage.py import_velo_weights --missing-only || echo "warning: vELO seed failed (retry via Load vELO weights)"

# Create superuser if not exists
#echo "Creating superuser if not exists..."
#uv run manage.py ensuresuperuser

# Run a background process for the life of the container, starting it again if it fails.
# db_worker exits when the database is briefly unreachable, and nothing else brings it
# back: the web server stays up and looks healthy while no tasks run. A clean
# exit (status 0) is final.
keep_running() {
  until "$@"; do
    echo "'$*' exited with status $?; starting it again in 5 seconds..."
    sleep 5
  done
}

# Start the background task worker
echo "Starting background task worker..."
keep_running uv run manage.py db_worker &

# Start the scheduler (replaces external cron service)
echo "Starting scheduler..."
keep_running uv run manage.py scheduler &

# Start the server with Granian.
# Bound workers x blocking-threads: each blocking thread can hold one persistent DB
# connection, and Granian auto-sizes blocking-threads from the (shared, large) host
# CPU count if left unset — which exhausted Postgres ("too many clients already").
# Peak web DB connections = WEB_WORKERS x WEB_BLOCKING_THREADS. Tune via env if needed.
echo "Starting server with Granian..."
# Bind :: rather than 0.0.0.0. Railway's private network is IPv6-only, so a service
# listening on 0.0.0.0 is unreachable at its *.railway.internal name -- which is how
# the Discord bot is meant to reach this API without leaving Railway. On Linux a ::
# socket is dual-stack (IPV6_V6ONLY defaults to 0), so IPv4 traffic from the public
# edge is still accepted; that dual behaviour is the thing to re-check if the public
# site ever stops responding after a base-image change.
uv run granian gotta_bike_platform.wsgi:application --interface wsgi --host :: --port "${PORT:-8000}" \
  --workers "${WEB_WORKERS:-2}" --blocking-threads "${WEB_BLOCKING_THREADS:-2}"