#!/bin/bash
# Regenerate fixtures/<framework>/{raw,recipe}.jsonl from real framework runs.
# Needs: otelcol-contrib on PATH (or OTELCOL=...), and a venv with
# google-adk, strands-agents, opentelemetry-sdk, opentelemetry-exporter-otlp-proto-http, pyyaml.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
PY="${PY:-python}"
OTELCOL="${OTELCOL:-otelcol-contrib}"

for fw in adk strands; do
  out="$root/fixtures/$fw"
  mkdir -p "$out"; rm -f "$out"/raw.jsonl "$out"/recipe.jsonl
  cfg="$(mktemp)"
  "$PY" "$here/make_collector_config.py" "$root/collector/otel-collector.yaml" "$cfg" "$out"
  "$OTELCOL" --config "$cfg" >"$out/.collector.log" 2>&1 &
  pid=$!
  for _ in $(seq 50); do curl -s -o /dev/null http://127.0.0.1:4318/v1/traces -X POST -H 'Content-Type: application/json' -d '{}' && break; sleep 0.2; done
  (cd "$here" && "$PY" "${fw}_fixture.py")
  sleep 2
  kill "$pid"; wait "$pid" 2>/dev/null || true
  rm -f "$cfg" "$out/.collector.log"
  echo "$fw: $(wc -l <"$out/raw.jsonl") raw lines, $(wc -l <"$out/recipe.jsonl") recipe lines"
done
