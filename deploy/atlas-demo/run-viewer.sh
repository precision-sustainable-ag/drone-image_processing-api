#!/usr/bin/env bash
# Run only inside an Atlas development allocation. Demo only.
set -euo pipefail
umask 077
[[ "$(hostname -s)" == atlas-devel-* ]] && [[ -n "${SLURM_JOB_ID:-}" ]] || {
    echo "Run inside an Atlas Slurm development allocation" >&2
    exit 1
}
port="${1:?API port required}"
bind="${2:-127.0.0.1}"
[[ "$port" =~ ^[0-9]+$ && "$port" -ge 1024 && "$port" -le 65535 ]]
[[ "$bind" == 127.0.0.1 || "$bind" == 0.0.0.0 ]]
api="$(cd "$(dirname "$0")/../.." && pwd -P)"
frontend="$api/../drone-image-manipulation/build"
tiler="$api/../drone-tiling-server"
project="/project/dash_drone/user/stephen.amerige"
root="$project/dpu-data"
venv_api="$project/venv/drone-image_processing-api-apptainer-py311"
venv_tiler="$project/venv/drone-tiling-server-apptainer-py314"
org="b31408b9-b0d9-4437-962e-10a1bdd30688"
flight="3b2ed4b1-18ba-46fd-9d14-3fb0d09622ed"
flight_dir="$root/site-id/$org/flights/$flight"
secret="$HOME/.config/drone-pilot-upload/atlas-sandbox/secrets.env"
private="$HOME/.config/drone-data-viewer/atlas-demo"
mkdir -p "$private"
chmod 700 "$private"
password_file="$private/password"
if [[ ! -e "$password_file" ]]; then
    (set -o noclobber; python3 -c 'import secrets; print(secrets.token_hex(16))' > "$password_file")
fi
[[ -f "$password_file" && ! -L "$password_file" && -O "$password_file" ]]
chmod 600 "$password_file"
read -r password < "$password_file"
[[ "$password" =~ ^[0-9a-f]{32}$ ]]
[[ -r "$secret" && -r "$frontend/index.html" && -f "$tiler/main.py" && -d "$flight_dir" ]]
logdir="$(mktemp -d "$private/session.XXXXXXXX")"
echo "Private service logs: $logdir"
echo "Browser username: viewer (password in $password_file)"
token="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
internal="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
[[ "$internal" != "$port" ]]
module load apptainer/1.4.3
# The existing project mount supplies repositories and venvs. Explicitly
# bind the demonstration flight read-only in both containers.
mount="$flight_dir:$flight_dir:ro"
tiler_pid=""
api_pid=""
invite_file=""
invite_token=""
invite_expiry=""
cleanup() {
    trap - EXIT INT TERM
    if [[ -n "$invite_file" ]]; then rm -f -- "$invite_file"; fi
    for pid in "$api_pid" "$tiler_pid"; do
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
    done
    for pid in "$api_pid" "$tiler_pid"; do
        if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
    done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [[ "$bind" == 0.0.0.0 ]]; then
    invite_token="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    invite_expiry="$(( $(date +%s) + 4 * 3600 ))"
    candidate="$private/invite-${SLURM_JOB_ID}-${port}"
    (set -o noclobber; printf '%s\n' "$invite_token" > "$candidate")
    invite_file="$candidate"
    echo "Private invitation credential file: $invite_file (expires in four hours or at session end)"
fi
(
    cd "$tiler"
    unset APPTAINERENV_MONGODB_URI APPTAINERENV_DPU_MONGODB_CONNECTION_STRING
    export APPTAINERENV_COG_STORAGE_PATH="$root"
    export APPTAINERENV_TILER_ALLOWED_ORGANIZATIONS="$org"
    export APPTAINERENV_TILER_SERVICE_TOKEN="$token"
    export APPTAINERENV_PORT="$internal"
    exec apptainer exec --cleanenv --bind "$mount" \
        "$project/drone-data-viewer-images/python-3.14-bookworm.sif" "$venv_tiler/bin/python" main.py
) > "$logdir/tiler.log" 2>&1 &
tiler_pid=$!
ready=0
for _ in $(seq 1 90); do
    kill -0 "$tiler_pid" 2>/dev/null || break
    if curl --noproxy '*' --silent --fail --max-time 1 \
        "http://127.0.0.1:$internal/health" >/dev/null; then
        ready=1
        break
    fi
    sleep 1
done
if [[ "$ready" != 1 ]]; then
    echo "Tiler startup failed; inspect $logdir/tiler.log" >&2
    exit 1
fi
(
    cd "$api"
    source "$secret"
    : "${DPU_MONGODB_CONNECTION_STRING:?Missing MongoDB credentials}"
    export APPTAINERENV_MONGODB_URI="$DPU_MONGODB_CONNECTION_STRING"
    unset DPU_MONGODB_CONNECTION_STRING
    export APPTAINERENV_MONGODB_DATABASE=drone-pilot-atlas-sandbox
    export APPTAINERENV_MONGODB_COLLECTION=flight-information
    export APPTAINERENV_APP_STORAGE_DIR="$root"
    export APPTAINERENV_APP_FRONTEND_DIR="$frontend"
    export APPTAINERENV_APP_LOG_DIR="$logdir"
    export APPTAINERENV_ENVIRONMENT=sandbox
    export APPTAINERENV_VIEWER_DEMO_ORGANIZATION_ID="$org"
    export APPTAINERENV_VIEWER_DEMO_FLIGHT_ID="$flight"
    export APPTAINERENV_VIEWER_DEMO_SLURM_JOB_ID=21365127
    export APPTAINERENV_TILER_SERVICE_TOKEN="$token"
    export APPTAINERENV_VIEWER_DEMO_PASSWORD="$password"
    export APPTAINERENV_VIEWER_DEMO_INVITE_TOKEN="$invite_token"
    export APPTAINERENV_VIEWER_DEMO_INVITE_EXPIRY="$invite_expiry"
    export APPTAINERENV_TILER_INTERNAL_URL="http://127.0.0.1:$internal"
    exec apptainer exec --cleanenv --bind "$mount" \
        "$project/drone-data-viewer-images/python-3.11-bookworm.sif" "$venv_api/bin/python" -m gunicorn \
        --bind "$bind:$port" --workers 1 --threads 4 --timeout 60 \
        'demo_app:create_app()'
) > "$logdir/api.log" 2>&1 &
api_pid=$!
echo "API port: $port; internal tiler port: $internal"
# If either service exits, stop the other; do not leave a partial session.
wait -n "$api_pid" "$tiler_pid"
