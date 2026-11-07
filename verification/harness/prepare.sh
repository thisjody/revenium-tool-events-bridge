#!/usr/bin/env bash
# prepare.sh NAME PORT DEST [BRIDGE_REF]
#
# Builds one harness instance at DEST on this machine:
#   DEST/tools/        the harness, rendered for NAME (tool prefix NAME_) and collector port PORT (render.py)
#   DEST/bridge/src/   `git archive BRIDGE_REF src` of the bridge repo (default: HEAD of the repo this script is in)
#   DEST/DEPLOYED_SHA  the short sha of BRIDGE_REF, printed in RESULT.md
#   DEST/logs/
# Checks that the harness's transactionId namespace equals the bridge's TOOL_EVENT_NAMESPACE.
# Only committed code is copied: uncommitted changes in the working tree are NOT in the instance.
# Refuses if DEST exists. Env: BRIDGE_REPO (another clone of the bridge), PYTHON (default python3).
set -euo pipefail
N=${1:-}; PORT=${2:-}; DEST=${3:-}; REF=${4:-HEAD}
if [ -z "$N" ] || [ -z "$PORT" ] || [ -z "$DEST" ]; then
  echo "usage: prepare.sh NAME PORT DEST [BRIDGE_REF]" >&2; exit 2
fi
H=$(cd "$(dirname "$0")" && pwd)
REPO=${BRIDGE_REPO:-$(cd "$H/../.." && pwd)}
PY=${PYTHON:-python3}
[ ! -e "$DEST" ] || { echo "prepare.sh: refuse: $DEST exists" >&2; exit 3; }
SHA=$(git -C "$REPO" rev-parse --short --verify "$REF^{commit}")
"$PY" "$H/render.py" "$N" "$PORT" "$DEST"
mkdir -p "$DEST/bridge" "$DEST/logs"
git -C "$REPO" archive "$SHA" src | tar -x -C "$DEST/bridge"
printf '%s\n' "$SHA" > "$DEST/DEPLOYED_SHA"
ns_h=$(grep -o 'uuid.UUID("[0-9a-f-]*")' "$DEST/tools/supervisor.py" | head -1)
ns_b=$(grep -o 'TOOL_EVENT_NAMESPACE = uuid.UUID("[0-9a-f-]*")' "$DEST/bridge/src/revenium_tool_events/events.py" | sed 's/TOOL_EVENT_NAMESPACE = //')
[ "$ns_h" = "$ns_b" ] || { echo "prepare.sh: namespace mismatch: harness $ns_h bridge $ns_b" >&2; exit 3; }
echo "prepared $DEST: instance $N, prefix ${N}_, collector port $PORT, bridge $SHA"
