#!/usr/bin/env bash
set -euo pipefail
set +x
: "${GITHUB_RELEASE_TOKEN:?Set the protected, masked GitLab release credential}"
: "${CI_COMMIT_TAG:?Releases require a protected version tag}"
test "${CI_COMMIT_REF_PROTECTED:-false}" = true
version="$(python3 -c 'from collector import __version__; print(__version__)')"
test "$CI_COMMIT_TAG" = "v$version"
image="ghcr.io/wernergrillmeier/infoblox-kentik-collector:$version"
# Credentials are scoped to this job and never passed as build arguments.
export DOCKER_CONFIG
DOCKER_CONFIG="$(mktemp -d)"
cleanup() {
  docker logout ghcr.io >/dev/null 2>&1 || true
  python3 -c 'import os, shutil; shutil.rmtree(os.environ["DOCKER_CONFIG"])'
}
trap cleanup EXIT
printf '%s' "$GITHUB_RELEASE_TOKEN" | docker login ghcr.io -u WernerGrillmeier --password-stdin
python3 ci/github-release.py --check
# Never rebuild an already-published version tag.
if docker buildx imagetools inspect "$image" >/dev/null 2>&1; then
  echo 'Image version already exists; preserving it.'
else
  docker buildx build --platform linux/amd64,linux/arm64 \
    --label "org.opencontainers.image.source=https://github.com/WernerGrillmeier/infoblox-kentik-collector" \
    --label "org.opencontainers.image.revision=$CI_COMMIT_SHA" \
    --tag "$image" --push .
fi
python3 ci/github-release.py
