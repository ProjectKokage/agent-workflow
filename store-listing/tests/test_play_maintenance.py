"""Offline unit tests for store_listing.play_maintenance."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

from store_listing import play_maintenance as pm
from store_listing import sync_store_listing as ssl


def sample_common_json(
    *,
    package: str = "com.example.demo",
    support_email: str = "user_support@example.com",
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "androidApplicationId": package,
        "contacts": {
            "supportEmail": support_email,
        },
    }


def write_repo(root: Path, common_doc: dict[str, Any]) -> Path:
    meta = root / "store" / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "common.json").write_text(json.dumps(common_doc), encoding="utf-8")
    return root


def fake_play_credentials() -> ssl.GooglePlayCredentials:
    return ssl.GooglePlayCredentials(
        service_account_path=Path("/tmp/fake-sa.json"),
        client_email="bot@example.iam.gserviceaccount.com",
        private_key_pem="-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
        token_uri="https://oauth2.googleapis.com/token",
    )


class FakeGooglePlayServer:
    def __init__(
        self,
        *,
        package: str = "com.example.demo",
        details: dict[str, Any] | None = None,
        tracks: dict[str, list[dict[str, Any]]] | None = None,
        listings: list[dict[str, Any]] | None = None,
    ) -> None:
        self.package = package
        self.live_details: dict[str, Any] = copy.deepcopy(
            details
            if details is not None
            else {
                "defaultLanguage": "ja-JP",
                "contactWebsite": "https://example.com/",
                "contactEmail": "old@example.com",
                "contactPhone": "+815012345678",
            }
        )
        self.live_tracks: dict[str, list[dict[str, Any]]] = copy.deepcopy(
            tracks
            if tracks is not None
            else {
                "internal": [
                    {"status": "draft"},
                    {
                        "name": "2 (0.0.1)",
                        "versionCodes": ["2"],
                        "releaseNotes": [
                            {"language": "ja-JP", "text": "テストリリース"}
                        ],
                        "status": "completed",
                    },
                ]
            }
        )
        self.live_listings: list[dict[str, Any]] = copy.deepcopy(
            listings
            if listings is not None
            else [{"language": "ja-JP", "title": "Example App"}]
        )
        self._next_edit_num = 1
        self.edits: dict[str, dict[str, Any]] = {}
        self.deleted_edits: list[str] = []
        self.validated_edits: list[str] = []
        self.committed_edits: list[tuple[str, str]] = []
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.path == "/token":
            return 200, json.dumps({"access_token": "tok", "expires_in": 3600}).encode()

        payload = json.loads(body.decode("utf-8")) if body else None
        full_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.requests.append((method, full_path, payload))

        prefix = f"/androidpublisher/v3/applications/{self.package}/edits"
        if method == "POST" and parsed.path == prefix:
            edit_id = f"edit-{self._next_edit_num}"
            self._next_edit_num += 1
            self.edits[edit_id] = {
                "details": copy.deepcopy(self.live_details),
                "tracks": copy.deepcopy(self.live_tracks),
                "listings": copy.deepcopy(self.live_listings),
            }
            return 200, json.dumps({"id": edit_id}).encode()

        if not parsed.path.startswith(prefix + "/"):
            return 404, json.dumps({"error": f"Unknown path {parsed.path}"}).encode()

        rest = parsed.path[len(prefix) + 1 :]
        if ":" in rest and "/" not in rest:
            edit_id, action = rest.split(":", 1)
            if edit_id not in self.edits:
                return 404, b'{"error":"edit not found"}'
            if method == "POST" and action == "validate":
                self.validated_edits.append(edit_id)
                return 200, json.dumps({"id": edit_id}).encode()
            if method == "POST" and action == "commit":
                self.committed_edits.append((edit_id, parsed.query))
                staged = self.edits.pop(edit_id)
                self.live_details = copy.deepcopy(staged["details"])
                self.live_tracks = copy.deepcopy(staged["tracks"])
                return 200, json.dumps({"id": edit_id}).encode()
            return 400, b'{"error":"unsupported action"}'

        parts = rest.split("/")
        edit_id = parts[0]
        if edit_id not in self.edits:
            return 404, b'{"error":"edit not found"}'
        staged = self.edits[edit_id]

        if len(parts) == 1 and method == "DELETE":
            self.edits.pop(edit_id)
            self.deleted_edits.append(edit_id)
            return 204, b""

        if len(parts) == 2 and parts[1] == "listings" and method == "GET":
            return 200, json.dumps({"listings": staged["listings"]}).encode()

        if len(parts) == 2 and parts[1] == "details":
            if method == "GET":
                return 200, json.dumps(staged["details"]).encode()
            if method == "PUT":
                assert isinstance(payload, dict)
                staged["details"] = copy.deepcopy(payload)
                return 200, json.dumps(staged["details"]).encode()

        if len(parts) == 3 and parts[1] == "tracks":
            track = urllib.parse.unquote(parts[2])
            if method == "GET":
                return 200, json.dumps(
                    {"track": track, "releases": staged["tracks"].get(track, [])}
                ).encode()
            if method == "PUT":
                assert isinstance(payload, dict)
                staged["tracks"][track] = copy.deepcopy(payload["releases"])
                return 200, json.dumps(payload).encode()

        return 404, json.dumps({"error": f"Unhandled {method} {parsed.path}"}).encode()


class TestOfflineValidation(unittest.TestCase):
    def test_loads_contact_email_and_tracks_from_common_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = write_repo(Path(td), sample_common_json())
            spec = pm.load_play_maintenance_spec(
                repo,
                sync_contact_email=True,
                prune_tracks=["internal", "internal", "alpha"],
            )
            self.assertEqual(spec.android_package, "com.example.demo")
            self.assertEqual(spec.contact_email, "user_support@example.com")
            self.assertEqual(spec.prune_empty_draft_tracks, ("internal", "alpha"))

    def test_rejects_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = write_repo(Path(td), sample_common_json())
            # No operations requested
            with self.assertRaises(ssl.StoreSyncError):
                pm.load_play_maintenance_spec(repo)
            # Both sync and explicit email
            with self.assertRaises(ssl.StoreSyncError):
                pm.load_play_maintenance_spec(
                    repo,
                    sync_contact_email=True,
                    explicit_contact_email="a@example.com",
                )
            # Malformed email
            with self.assertRaises(ssl.StoreSyncError):
                pm.load_play_maintenance_spec(
                    repo, explicit_contact_email="not-an-email"
                )
            # Placeholder email
            bad_repo = write_repo(
                Path(td) / "placeholder",
                sample_common_json(support_email="PENDING_EMAIL@example.com"),
            )
            with self.assertRaises(ssl.StoreSyncError):
                pm.load_play_maintenance_spec(bad_repo, sync_contact_email=True)
            # Invalid track name
            with self.assertRaises(ssl.StoreSyncError):
                pm.load_play_maintenance_spec(repo, prune_tracks=["internal/bad"])

    def test_is_empty_draft_release_strictness(self) -> None:
        self.assertTrue(pm.is_empty_draft_release({"status": "draft"}))
        self.assertTrue(
            pm.is_empty_draft_release({"status": "draft", "versionCodes": []})
        )
        self.assertTrue(
            pm.is_empty_draft_release(
                {"status": "draft", "name": "  ", "releaseNotes": []}
            )
        )
        # Non-empty drafts or drafts with extra fields must NOT be pruned
        self.assertFalse(
            pm.is_empty_draft_release({"status": "draft", "versionCodes": ["4"]})
        )
        self.assertFalse(
            pm.is_empty_draft_release({"status": "draft", "name": "4 (0.2.0)"})
        )
        self.assertFalse(
            pm.is_empty_draft_release(
                {
                    "status": "draft",
                    "releaseNotes": [{"language": "ja-JP", "text": "notes"}],
                }
            )
        )
        self.assertFalse(
            pm.is_empty_draft_release({"status": "draft", "userFraction": 0.5})
        )
        self.assertFalse(
            pm.is_empty_draft_release({"status": "completed", "versionCodes": ["2"]})
        )
        self.assertFalse(pm.is_empty_draft_release({"status": "halted"}))
        self.assertFalse(pm.is_empty_draft_release({"status": "inProgress"}))


class TestGooglePlayMaintenance(unittest.TestCase):
    def test_dry_run_validates_and_discards_without_commit(self) -> None:
        server = FakeGooglePlayServer()
        spec = pm.PlayMaintenanceSpec(
            android_package="com.example.demo",
            contact_email="user_support@example.com",
            prune_empty_draft_tracks=("internal",),
        )
        logs: list[str] = []
        with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-jwt"):
            maint = pm.GooglePlayMaintenance(
                credentials=fake_play_credentials(),
                package_name="com.example.demo",
                transport=server.transport,
                log=logs.append,
            )
            ok = maint.run(spec, mode="dry-run")

        self.assertTrue(ok)
        self.assertEqual(server.validated_edits, ["edit-1"])
        self.assertEqual(server.committed_edits, [])
        self.assertEqual(server.deleted_edits, ["edit-1"])
        self.assertEqual(server.live_details["contactEmail"], "old@example.com")
        self.assertEqual(len(server.live_tracks["internal"]), 2)

        put_details = [
            payload
            for method, path, payload in server.requests
            if method == "PUT" and path.endswith("/details")
        ]
        self.assertEqual(len(put_details), 1)
        self.assertEqual(
            put_details[0],
            {
                "defaultLanguage": "ja-JP",
                "contactWebsite": "https://example.com/",
                "contactEmail": "user_support@example.com",
                "contactPhone": "+815012345678",
            },
        )
        put_tracks = [
            payload
            for method, path, payload in server.requests
            if method == "PUT" and path.endswith("/tracks/internal")
        ]
        self.assertEqual(len(put_tracks), 1)
        self.assertEqual(len(put_tracks[0]["releases"]), 1)
        self.assertEqual(put_tracks[0]["releases"][0]["name"], "2 (0.0.1)")
        self.assertEqual(put_tracks[0]["releases"][0]["status"], "completed")

    def test_apply_commits_and_verifies_in_fresh_edit(self) -> None:
        server = FakeGooglePlayServer()
        spec = pm.PlayMaintenanceSpec(
            android_package="com.example.demo",
            contact_email="user_support@example.com",
            prune_empty_draft_tracks=("internal",),
        )
        logs: list[str] = []
        with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-jwt"):
            maint = pm.GooglePlayMaintenance(
                credentials=fake_play_credentials(),
                package_name="com.example.demo",
                transport=server.transport,
                log=logs.append,
            )
            ok = maint.run(spec, mode="apply", commit_behavior="error_if_in_review")

        self.assertTrue(ok)
        self.assertEqual(server.validated_edits, ["edit-1"])
        self.assertEqual(
            server.committed_edits,
            [("edit-1", "changesInReviewBehavior=ERROR_IF_IN_REVIEW")],
        )
        # Committed edit-1 must NOT be deleted; verification edit-2 MUST be deleted.
        self.assertEqual(server.deleted_edits, ["edit-2"])
        self.assertEqual(
            server.live_details["contactEmail"], "user_support@example.com"
        )
        self.assertEqual(server.live_details["defaultLanguage"], "ja-JP")
        self.assertEqual(
            server.live_details["contactWebsite"], "https://example.com/"
        )
        self.assertEqual(server.live_details["contactPhone"], "+815012345678")
        self.assertEqual(len(server.live_tracks["internal"]), 1)
        self.assertEqual(server.live_tracks["internal"][0]["name"], "2 (0.0.1)")
        self.assertTrue(
            any("GOOGLE_PLAY_MAINTENANCE_APPLY=PASS" in line for line in logs)
        )
        self.assertTrue(
            any("GOOGLE_PLAY_MAINTENANCE_VERIFY=PASS" in line for line in logs)
        )

    def test_apply_supersede_in_review_uses_cancel_behavior(self) -> None:
        server = FakeGooglePlayServer()
        spec = pm.PlayMaintenanceSpec(
            android_package="com.example.demo",
            contact_email="user_support@example.com",
            prune_empty_draft_tracks=(),
        )
        with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-jwt"):
            maint = pm.GooglePlayMaintenance(
                credentials=fake_play_credentials(),
                package_name="com.example.demo",
                transport=server.transport,
                log=lambda _msg: None,
            )
            ok = maint.run(spec, mode="apply", commit_behavior="supersede_in_review")

        self.assertTrue(ok)
        self.assertEqual(
            server.committed_edits,
            [("edit-1", "changesInReviewBehavior=CANCEL_IF_IN_REVIEW")],
        )
        self.assertEqual(server.deleted_edits, ["edit-2"])

    def test_apply_noop_when_already_in_sync(self) -> None:
        server = FakeGooglePlayServer(
            details={
                "defaultLanguage": "ja-JP",
                "contactEmail": "user_support@example.com",
            },
            tracks={
                "internal": [
                    {
                        "name": "2 (0.0.1)",
                        "versionCodes": ["2"],
                        "status": "completed",
                    }
                ]
            },
        )
        spec = pm.PlayMaintenanceSpec(
            android_package="com.example.demo",
            contact_email="user_support@example.com",
            prune_empty_draft_tracks=("internal",),
        )
        logs: list[str] = []
        with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-jwt"):
            maint = pm.GooglePlayMaintenance(
                credentials=fake_play_credentials(),
                package_name="com.example.demo",
                transport=server.transport,
                log=logs.append,
            )
            ok = maint.run(spec, mode="apply")

        self.assertTrue(ok)
        self.assertEqual(server.validated_edits, [])
        self.assertEqual(server.committed_edits, [])
        self.assertEqual(server.deleted_edits, ["edit-1", "edit-2"])
        puts = [req for req in server.requests if req[0] == "PUT"]
        self.assertEqual(puts, [])
        self.assertTrue(
            any("GOOGLE_PLAY_MAINTENANCE_APPLY=NOOP" in line for line in logs)
        )

    def test_verify_fails_on_mismatch_and_cleans_up_edit(self) -> None:
        server = FakeGooglePlayServer()
        spec = pm.PlayMaintenanceSpec(
            android_package="com.example.demo",
            contact_email="user_support@example.com",
            prune_empty_draft_tracks=("internal",),
        )
        logs: list[str] = []
        with mock.patch.object(ssl, "sign_rs256_jwt", return_value="fake-jwt"):
            maint = pm.GooglePlayMaintenance(
                credentials=fake_play_credentials(),
                package_name="com.example.demo",
                transport=server.transport,
                log=logs.append,
            )
            ok = maint.run(spec, mode="verify")

        self.assertFalse(ok)
        self.assertEqual(server.deleted_edits, ["edit-1"])
        self.assertTrue(
            any("GOOGLE_PLAY_MAINTENANCE_VERIFY=FAIL" in line for line in logs)
        )

    def test_cli_check_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = write_repo(Path(td), sample_common_json())
            rc = pm.main(
                [
                    "--repo-root",
                    str(repo),
                    "--sync-contact-email",
                    "--prune-empty-drafts",
                    "internal",
                    "--mode",
                    "check",
                ]
            )
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
