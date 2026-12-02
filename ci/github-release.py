"""Publish the installation asset after a protected GitLab tag reaches GitHub."""

import argparse
import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "WernerGrillmeier/infoblox-kentik-collector"
API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(path, method="GET", body=None, *, content_type="application/json", upload=False):
    token = os.environ["GITHUB_RELEASE_TOKEN"]
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    req = Request((UPLOADS if upload else API) + path, data=data, method=method, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": content_type,
    })
    with build_opener(NoRedirect()).open(req, timeout=30) as response:
        payload = response.read()
        return json.loads(payload) if payload else None


def verify_tag(tag, commit):
    for attempt in range(40):
        try:
            obj = request(f"/repos/{REPO}/git/ref/tags/{tag}")["object"]
            for _ in range(5):
                if obj["type"] != "tag":
                    break
                obj = request(f"/repos/{REPO}/git/tags/{obj['sha']}")["object"]
            if obj["type"] != "commit" or obj["sha"] != commit:
                raise ValueError("GitHub tag differs from the GitLab release commit.")
            return
        except HTTPError as exc:
            if exc.code != 404:
                raise
            exc.close()
            if attempt == 39:
                raise ValueError("GitHub tag is not mirrored yet; retry after mirror recovery.") from None
            time.sleep(10)


def verify_credentials():
    owner = REPO.split("/")[0]
    if request("/user")["login"].lower() != owner.lower():
        raise ValueError("Release credential belongs to a different account.")
    if not request(f"/repos/{REPO}").get("permissions", {}).get("push"):
        raise ValueError("Release account lacks repository write access.")
    basic = base64.b64encode(f"{owner}:{os.environ['GITHUB_RELEASE_TOKEN']}".encode()).decode()
    req = Request(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{REPO.lower()}:pull,push",
                  headers={"Authorization": "Basic " + basic})
    with build_opener(NoRedirect()).open(req, timeout=30) as response:
        if not json.loads(response.read()).get("token"):
            raise ValueError("GHCR did not grant an authentication token.")
    print("GitHub account/repository access and GHCR authentication verified; nothing published.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-credentials", action="store_true")
    args = parser.parse_args()
    if args.check_credentials:
        verify_credentials()
        return
    tag = os.environ["CI_COMMIT_TAG"]
    commit = os.environ["CI_COMMIT_SHA"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid release identity.")
    verify_tag(tag, commit)
    if args.check:
        print("GitHub mirror contains the exact release commit.")
        return
    try:
        release = request(f"/repos/{REPO}/releases/tags/{tag}")
    except HTTPError as exc:
        if exc.code != 404:
            raise
        exc.close()
        release = request(f"/repos/{REPO}/releases", "POST", {
            "tag_name": tag, "name": tag,
            "body": Path("docs/RELEASE.md").read_text(encoding="utf-8"),
        })
    asset = re.sub(r"image: ghcr\.io/[^\s]+", f"image: ghcr.io/wernergrillmeier/infoblox-kentik-collector:{tag[1:]}",
                   Path("compose.yaml").read_text(encoding="utf-8")).encode()
    for existing in release.get("assets", []):
        if existing["name"] == "compose.yaml":
            print("Release already contains compose.yaml; preserved existing asset.")
            return
    request(f"/repos/{REPO}/releases/{release['id']}/assets?name=compose.yaml", "POST", asset,
            content_type="application/yaml", upload=True)
    print(f"Published {tag} installation asset.")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        print(f"GitHub release request failed (HTTP {exc.code}); response body omitted.", file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, KeyError):
        print("Release failed; check the protected credential, version tag and mirror status.", file=sys.stderr)
        sys.exit(1)
