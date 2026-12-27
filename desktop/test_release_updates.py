"""Offline tests for the Linux release notifier."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import release_updates as updates


def body(tag="v1.3.0", draft=False, prerelease=False, **fields):
    return json.dumps(dict(tag_name=tag, draft=draft, prerelease=prerelease, **fields)).encode()


class ReleaseUpdatesTests(unittest.TestCase):
    def test_strict_stable_versions_and_fixed_page(self):
        self.assertEqual(updates.newer_release(body("v1.10.0")), "v1.10.0")
        self.assertEqual(updates.newer_release(body("v2.0.0", html_url="https://wrong.invalid/")), "v2.0.0")
        self.assertEqual(updates.release_url("v2.0.0"),
                         "https://github.com/uri-travoski/Encrypter/releases/tag/v2.0.0")
        for tag in ("v1.1.0", "v1.0.0", "v0.99.99", "1.3.0", "v01.3.0", "v1.3.0-beta", "v1.3.0?x", None):
            with self.subTest(tag=tag):
                self.assertIsNone(updates.newer_release(body(tag)))
        self.assertIsNone(updates.newer_release(body(draft=True)))
        self.assertIsNone(updates.newer_release(body(prerelease=True)))
        with self.assertRaises(ValueError):
            updates.release_url("v1.0.0/other")

    def test_invalid_responses_fail(self):
        for response in (b"{}", b"[]", b"null", b"\xff", b" " * (updates.MAX_RESPONSE + 1),
                         body(draft=0), body(prerelease="false")):
            with self.subTest(size=len(response)):
                with self.assertRaises(updates.UpdateUnavailable):
                    updates.newer_release(response)

    def test_gh_uses_existing_auth_without_reading_the_token(self):
        with patch.object(updates.shutil, "which", return_value="/usr/bin/gh"), \
                patch.object(updates.subprocess, "run") as run, \
                patch.object(updates, "_stored_token") as keyring:
            run.return_value.stdout = body()
            self.assertEqual(updates.check_release(), "v1.3.0")
        command = run.call_args.args[0]
        self.assertEqual(command, ["/usr/bin/gh", "api", "--hostname", "github.com",
                                   "--method", "GET", updates.RELEASE_API])
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("GH_DEBUG", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["env"]["GH_PROMPT_DISABLED"], "1")
        keyring.assert_not_called()

    def test_stored_token_is_used_if_gh_fails(self):
        token = "github_pat_example"
        with patch.object(updates, "_gh_release", side_effect=updates.UpdateUnavailable), \
                patch.object(updates, "_stored_token", return_value=token), \
                patch.object(updates, "_token_release", return_value="v1.3.0") as request:
            self.assertEqual(updates.check_release(), "v1.3.0")
        request.assert_called_once_with(token)

    def test_token_https_request_rejects_redirect_without_reading_body(self):
        token = "github_pat_example"
        with patch.object(updates.http.client, "HTTPSConnection") as https:
            client = https.return_value
            response = client.getresponse.return_value
            response.status = 302
            with self.assertRaises(updates.UpdateUnavailable):
                updates._token_release(token)
        https.assert_called_once_with("api.github.com", timeout=8)
        client.request.assert_called_once()
        self.assertEqual(client.request.call_args.args, ("GET", updates.RELEASE_API))
        self.assertEqual(client.request.call_args.kwargs["headers"]["Authorization"], f"Bearer {token}")
        response.read.assert_not_called()
        client.close.assert_called_once()

    def test_invalid_token_never_opens_network_connection(self):
        with patch.object(updates.http.client, "HTTPSConnection") as https:
            for token in (None, "ghp_classic", "github_pat_invalid\r\nInjected: header"):
                with self.assertRaises(updates.UpdateUnavailable):
                    updates._token_release(token)
        https.assert_not_called()

    def test_success_is_throttled_while_manual_check_bypasses_it(self):
        with TemporaryDirectory() as directory, patch.object(updates.time, "time", return_value=1000), \
                patch.object(updates, "check_release", return_value="v1.3.0") as check:
            state = Path(directory) / "state" / "last-update-check"
            self.assertEqual(updates.check_for_update(state), "v1.3.0")
            self.assertFalse(updates.check_due(state, 1000 + updates.CHECK_INTERVAL - 1))
            self.assertTrue(updates.check_due(state, 1000 + updates.CHECK_INTERVAL))
            self.assertTrue(updates.check_due(state, 999))
            self.assertIsNone(updates.check_for_update(state))
            check.assert_called_once()
            self.assertEqual(updates.check_for_update(state, manual=True), "v1.3.0")
            self.assertEqual(check.call_count, 2)

    def test_failed_check_does_not_save_timestamp(self):
        with TemporaryDirectory() as directory, \
                patch.object(updates, "check_release", side_effect=updates.UpdateUnavailable):
            state = Path(directory) / "state" / "last-update-check"
            with self.assertRaises(updates.UpdateUnavailable):
                updates.check_for_update(state)
            self.assertFalse(state.exists())


if __name__ == "__main__":
    unittest.main()
