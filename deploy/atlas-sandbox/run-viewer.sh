#!/usr/bin/env bash
# Bounded Atlas development sandbox. Loopback by default; explicit OOD opt-in.
set +x
set -euo pipefail
umask 077

fail() { echo "Sandbox: $*" >&2; exit 1; }

[[ $# -ge 1 && $# -le 2 && "$1" =~ ^[0-9]{1,5}$ ]] || fail "Usage: run-viewer.sh <API port> [--ood]"
api_bind=127.0.0.1
if [[ $# == 2 ]]; then
    [[ "$2" == --ood ]] || fail "Only --ood is supported"
    api_bind=0.0.0.0
fi
port=$((10#$1))
(( port >= 1024 && port <= 65535 )) || fail "Invalid API port"
[[ "$(hostname -s)" == atlas-devel-* && -n "${SLURM_JOB_ID:-}" ]] ||
    fail "Run inside an Atlas development allocation"
nodes=$(squeue -h -j "$SLURM_JOB_ID" -u "$(id -un)" -t RUNNING -o '%N')
[[ -n "$nodes" ]] || fail "Allocation not running"
allocated=$(scontrol show hostnames "$nodes")
grep -Fxq "$(hostname -s)" <<< "$allocated" || fail "Current host not allocated"

api=$(cd "$(dirname "$0")/../.." && pwd -P)
private="$HOME/.config/drone-data-viewer/atlas-sandbox"
secret="$HOME/.config/drone-pilot-upload/atlas-sandbox/secrets.env"

# Parse private JSON as data, never as shell commands. The operator supplies
# exactly two approved fixtures; their identities do not belong in this repo.
settings=$(python3 - "$private" "$secret" <<'PY'
import json
import os
import re
import stat
import sys
from pathlib import Path
from uuid import UUID

def require(condition):
    if not condition:
        raise ValueError("Invalid private sandbox configuration")

def private_stat(path, directory=False):
    info = path.lstat()
    require((stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode))
    require(info.st_uid == os.getuid() and not (info.st_mode & 0o077))

def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result

def canonical_dir(value):
    require(isinstance(value, str) and not any(c in value for c in ":\n\r,\x00"))
    path = Path(value)
    require(path.is_absolute() and path.resolve(strict=True) == path and path.is_dir())
    return path

def uuid(value):
    require(isinstance(value, str) and str(UUID(value)) == value)
    return value

try:
    private = Path(sys.argv[1])
    private_stat(private, directory=True)
    require(private.resolve(strict=True) == private)
    scope = private / "scope.json"
    private_stat(scope)
    private_stat(Path(sys.argv[2]))
    with scope.open("rb") as stream:
        raw = stream.read(8193)
    require(len(raw) <= 8192)
    config = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(config, dict) and set(config) == {
        "project_root", "frontend_dir", "tiler_dir", "organization_id", "flight_jobs"
    })
    project = canonical_dir(config["project_root"])
    frontend = canonical_dir(config["frontend_dir"])
    tiler = canonical_dir(config["tiler_dir"])
    org = uuid(config["organization_id"])
    jobs = config["flight_jobs"]
    require(isinstance(jobs, dict) and len(jobs) == 2)
    for flight, job in jobs.items():
        uuid(flight)
        require(isinstance(job, str) and re.fullmatch(r"[0-9]{1,20}", job))
        canonical_dir(str(project / "dpu-data" / "site-id" / org / "flights" / flight))
    print(project)
    print(frontend)
    print(tiler)
    print(org)
    print(json.dumps(jobs, separators=(",", ":")))
    print(*sorted(jobs), sep="\n")
except (OSError, ValueError, TypeError, RuntimeError):
    sys.exit("Invalid or unavailable private sandbox configuration")
PY
)
mapfile -t config <<< "$settings"
[[ "${#config[@]}" == 7 ]] || fail "Invalid parsed configuration"
project="${config[0]}"
frontend="${config[1]}"
tiler="${config[2]}"
org="${config[3]}"
jobs="${config[4]}"
flights=("${config[5]}" "${config[6]}")
source_dir="$project/dpu-data/site-id/$org/flights"
images="$project/drone-data-viewer-images"
venv_api="$project/venv/drone-image_processing-api-apptainer-py311"
venv_tiler="$project/venv/drone-tiling-server-apptainer-py314"
[[ -r "$frontend/index.html" && -f "$tiler/main.py" && -f "$api/demo_app.py" ]] ||
    fail "Missing application files"
for version in 3.11 3.14; do
    [[ -f "$images/python-$version-bookworm.sif" && -r "$images/python-$version-bookworm.sif" ]] ||
        fail "Missing Python $version image"
done

module load apptainer/1.4.3

# --cleanenv alone does not suppress APPTAINERENV_/SINGULARITYENV_ overrides.
# Preserve site mount defaults; the configured namespace is not OS confinement.
clear_container_overrides() {
    local name
    while IFS= read -r name; do
        case "$name" in
            APPTAINERENV_*|SINGULARITYENV_*) unset "$name" ;;
        esac
    done < <(compgen -e)
}
clear_container_overrides
unset DPU_MONGODB_CONNECTION_STRING MONGODB_URI
export APPTAINERENV_PYTHONDONTWRITEBYTECODE=1

# Check the requested port and select a different temporary tiler port.
# Socket release before service bind is inherently subject to a race.
internal=$(python3 - "$port" "$api_bind" <<'PY'
import socket
import sys
with socket.socket() as api, socket.socket() as tiler:
    api.bind((sys.argv[2], int(sys.argv[1])))
    tiler.bind(("127.0.0.1", 0))
    print(tiler.getsockname()[1])
PY
)

session=$(mktemp -d "$private/session.XXXXXXXX")
view="$session/storage"
target_dir="$view/site-id/$org/flights"
api_pid=""
tiler_pid=""
password_file="$session/password"
invite_file=""
invite_token=""
invite_expiry=""
cleanup() {
    trap - EXIT INT TERM
    local pid flight
    for pid in "$api_pid" "$tiler_pid"; do
        if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
    done
    for pid in "$api_pid" "$tiler_pid"; do
        if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
    done
    rm -f -- "$password_file"
    if [[ -n "$invite_file" ]]; then rm -f -- "$invite_file"; fi
    for flight in "${flights[@]}"; do
        if [[ -d "$target_dir/$flight" ]]; then
            rmdir -- "$target_dir/$flight" || echo "Retained nonempty storage placeholder" >&2
        fi
    done
    if [[ -d "$view" ]]; then
        rmdir -- "$target_dir" "$view/site-id/$org" "$view/site-id" "$view" ||
            echo "Retained storage view for inspection" >&2
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$target_dir"
binds=()
for flight in "${flights[@]}"; do
    mkdir "$target_dir/$flight"
    binds+=(--bind "${source_dir}/${flight}:${target_dir}/${flight}:ro")
done

# Recheck the same storage mount arrangement used by both services.
for version in 3.11 3.14; do
    apptainer exec --cleanenv "${binds[@]}" \
        "$images/python-$version-bookworm.sif" \
        python - "$target_dir" "${flights[@]}" <<'PY'
import os
import sys
from pathlib import Path

target = Path(sys.argv[1])
expected = set(sys.argv[2:])
if {p.name for p in target.iterdir()} != expected:
    sys.exit("Unexpected sandbox storage scope")
for flight in expected:
    directory = target / flight
    if directory.resolve(strict=True) != directory or not (
        os.statvfs(directory).f_flag & os.ST_RDONLY
    ):
        sys.exit("Invalid sandbox read-only mount")
PY
done

python3 -c 'import secrets; print(secrets.token_hex(32))' > "$password_file"
read -r password < "$password_file"
token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
echo "Private session directory: $session"
echo "Browser username: viewer (session password file: $password_file)"
if [[ "$api_bind" == 0.0.0.0 ]]; then
    invite_token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    invite_expiry="$(( $(date +%s) + 4 * 3600 ))"
    # The per-user OOD renderer locates this owner-private credential by host
    # and API port. Never overwrite a stale or unexpected credential file.
    node=$(hostname -s)
    [[ "$node" =~ ^atlas-devel-[A-Za-z0-9-]+$ ]] || fail "Invalid OOD node name"
    candidate="$private/invite-$node-$port"
    (set -o noclobber; printf '%s\n' "$invite_token" > "$candidate")
    invite_file="$candidate"
    echo "Private invitation credential file: $invite_file (expires in four hours or at session end)"
fi

(
    cd "$tiler"
    export APPTAINERENV_COG_STORAGE_PATH="$view"
    export APPTAINERENV_TILER_ALLOWED_ORGANIZATIONS="$org"
    export APPTAINERENV_TILER_SERVICE_TOKEN="$token"
    export APPTAINERENV_PORT="$internal"
    exec apptainer exec --cleanenv "${binds[@]}" \
        "$images/python-3.14-bookworm.sif" "$venv_tiler/bin/python" main.py
) > "$session/tiler.log" 2>&1 &
tiler_pid=$!

wait_ready() {
    local pid=$1 url=$2
    for _ in $(seq 1 90); do
        kill -0 "$pid" 2>/dev/null || return 1
        if curl --noproxy '*' --silent --fail --max-time 1 "$url" >/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}
wait_ready "$tiler_pid" "http://127.0.0.1:$internal/health" ||
    fail "Tiler startup failed; inspect private tiler.log"

(
    cd "$api"
    # Existing operator-owned credential file; source only in the API child.
    source "$secret"
    : "${DPU_MONGODB_CONNECTION_STRING:?Missing MongoDB credentials}"
    clear_container_overrides
    export APPTAINERENV_PYTHONDONTWRITEBYTECODE=1
    export APPTAINERENV_MONGODB_URI="$DPU_MONGODB_CONNECTION_STRING"
    unset DPU_MONGODB_CONNECTION_STRING
    export APPTAINERENV_MONGODB_DATABASE=drone-pilot-atlas-sandbox
    export APPTAINERENV_MONGODB_COLLECTION=flight-information
    export APPTAINERENV_APP_STORAGE_DIR="$view"
    export APPTAINERENV_APP_FRONTEND_DIR="$frontend"
    export APPTAINERENV_APP_LOG_DIR="$session"
    export APPTAINERENV_ENVIRONMENT=sandbox
    export APPTAINERENV_VIEWER_DEMO_ORGANIZATION_ID="$org"
    export APPTAINERENV_VIEWER_SANDBOX_FLIGHT_JOBS="$jobs"
    export APPTAINERENV_VIEWER_SANDBOX_PASSWORD="$password"
    export APPTAINERENV_VIEWER_SANDBOX_INVITE_TOKEN="$invite_token"
    export APPTAINERENV_VIEWER_SANDBOX_INVITE_EXPIRY="$invite_expiry"
    export APPTAINERENV_VIEWER_DEMO_FLIGHT_ID=""
    export APPTAINERENV_VIEWER_DEMO_SLURM_JOB_ID=""
    export APPTAINERENV_VIEWER_DEMO_PASSWORD=""
    export APPTAINERENV_VIEWER_DEMO_INVITE_TOKEN=""
    export APPTAINERENV_VIEWER_DEMO_INVITE_EXPIRY=""
    export APPTAINERENV_TILER_SERVICE_TOKEN="$token"
    export APPTAINERENV_TILER_INTERNAL_URL="http://127.0.0.1:$internal"
    exec apptainer exec --cleanenv "${binds[@]}" \
        "$images/python-3.11-bookworm.sif" "$venv_api/bin/python" -m gunicorn \
        --bind "$api_bind:$port" --workers 1 --threads 4 --timeout 60 \
        'demo_app:create_app()'
) > "$session/api.log" 2>&1 &
api_pid=$!
wait_ready "$api_pid" "http://127.0.0.1:$port/" ||
    fail "API startup failed; inspect private api.log"
kill -0 "$tiler_pid" 2>/dev/null || fail "Tiler exited during API startup"

echo "Listeners: API ${api_bind}:$port; tiler 127.0.0.1:$internal"
echo "Startup responses received; authenticated smoke checks still required."
if wait -n "$api_pid" "$tiler_pid"; then
    fail "A service exited; ending sandbox session"
else
    fail "A service failed; ending sandbox session"
fi
