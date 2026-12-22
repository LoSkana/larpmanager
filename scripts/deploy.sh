#!/bin/bash

echo "Git pull main repository..."
git pull
git lfs pull

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$DIR/check_lfs.sh" || exit 1

pip install .

# From here stop at the first failure, so that a broken update never touches the running processes
set -e

python manage.py check
python manage.py compilemessages
python manage.py migrate
python manage.py import_features

python manage.py collectstatic --noinput
python manage.py compress
python manage.py reset_cache

echo "Stop tasks..."
pkill -f process_tasks || true

"$DIR/entrypoint.sh"

echo "Graceful restart..."

# Path to the Gunicorn PID file
PIDFILE="gunicorn.pid"

# Check if the PID file exists
if [ ! -f "$PIDFILE" ]; then
    echo "PID file not found: $PIDFILE"
    exit 1
fi

# Get the master process PID
MASTER_PID=$(cat "$PIDFILE")

# Get the PIDs of the child worker processes
WORKER_PIDS=$(pgrep -P "$MASTER_PID" || true)

# Check if any workers were found
if [ -z "$WORKER_PIDS" ]; then
    echo "No workers found for master PID $MASTER_PID"
    exit 1
fi

# Iterate over each worker PID and send the TERM signal with a delay
for PID in $WORKER_PIDS; do
    echo "Terminating worker PID: $PID"
    kill -TERM "$PID" || true

    # Wait 20 seconds before proceeding to the next worker
    sleep 20
done
