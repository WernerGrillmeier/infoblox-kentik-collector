#!/usr/bin/env bash
set -euo pipefail
case "${ARCH:?}" in amd64|arm64) ;; *) exit 2 ;; esac
image="collector-ci:${CI_PIPELINE_ID:?}-${ARCH}"
volume="collector-fixture-${CI_JOB_ID:?}"
cleanup() {
  docker volume rm "$volume" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker compose config --quiet
docker compose -f compose.yaml -f compose.build.yaml config --quiet
docker build --platform "linux/$ARCH" --pull --provenance=false -t "$image" .
docker run --rm --platform "linux/$ARCH" "$image" --version
docker run --rm --platform "linux/$ARCH" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=32m,mode=1777 \
  -v "$CI_PROJECT_DIR:/src:ro" -e PYTHONPATH=/app \
  --entrypoint python "$image" /src/tests/telegraf_smoke.py

# The opt-in experiment runs from stdin in an already-installed collector.
docker run --rm -i --platform "linux/$ARCH" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --entrypoint python "$image" - --help \
  < tools/native_cpu_probe.py
docker volume create "$volume" >/dev/null
docker run --rm --platform "linux/$ARCH" --user 0:0 -v "$volume:/config" \
  --entrypoint python "$image" -c \
  'from collector.config import save, validate; save("/config", validate({}), {"infoblox_token":"fixture", "kentik_email":"test@example.invalid", "kentik_token":"fixture"})'
docker run --rm --platform "linux/$ARCH" --read-only -v "$volume:/config:ro" "$image" validate
