"""Offline checks for release identity and credential routing."""

import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location("github_release", Path(__file__).parents[1] / "ci/github-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_credential_check_uses_only_read_requests_and_fixed_registry(self):
        with patch.dict(os.environ, {"GITHUB_RELEASE_TOKEN": "fixture-release-token"}), \
                patch.object(release, "request", side_effect=[{"login": "WernerGrillmeier"}, {"permissions": {"push": True}}]) as api, \
                patch.object(release, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"token":"fixture-registry-token"}'
            release.verify_credentials()
            self.assertEqual(api.call_args_list[0].args, ("/user",))
            self.assertEqual(api.call_args_list[1].args, (f"/repos/{release.REPO}",))
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertTrue(request.full_url.startswith("https://ghcr.io/token?"))
            self.assertNotIn("fixture-release-token", request.full_url)
            self.assertIsNone(request.data)

    def test_credential_check_rejects_wrong_account_before_registry(self):
        with patch.object(release, "request", return_value={"login": "another-user"}), patch.object(release, "build_opener") as opener:
            with self.assertRaises(ValueError):
                release.verify_credentials()
            opener.assert_not_called()

    def test_waits_for_mirror_and_resolves_annotated_tag(self):
        commit = "a" * 40
        replies = [HTTPError("https://api.github.com", 404, "not mirrored", {}, io.BytesIO()),
                   {"object": {"type": "tag", "sha": "b" * 40}},
                   {"object": {"type": "commit", "sha": commit}}]
        with patch.object(release, "request", side_effect=replies), patch.object(release.time, "sleep") as sleep:
            release.verify_tag("v1.2.3", commit)
            sleep.assert_called_once_with(10)

    def test_refuses_different_commit_before_publishing(self):
        with patch.object(release, "request", return_value={"object": {"type": "commit", "sha": "b" * 40}}):
            with self.assertRaises(ValueError):
                release.verify_tag("v1.2.3", "a" * 40)

    def test_auth_failure_is_not_treated_as_missing_tag(self):
        failure = HTTPError("https://api.github.com", 401, "denied", {}, io.BytesIO())
        with patch.object(release, "request", side_effect=failure), patch.object(release.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                release.verify_tag("v1.2.3", "a" * 40)
            sleep.assert_not_called()

    def test_release_credential_goes_in_header_not_url_or_body(self):
        with patch.dict(os.environ, {"GITHUB_RELEASE_TOKEN": "fixture-release-token"}), patch.object(release, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{}'
            release.request("/repos/example/repository/releases", "POST", {"tag_name": "v1.2.3"})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture-release-token")
            self.assertNotIn("fixture-release-token", request.full_url)
            self.assertEqual(json.loads(request.data), {"tag_name": "v1.2.3"})
            self.assertIsNone(release.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.invalid"))
