#!/usr/bin/env python3
"""Validate and execute safe Google Play Console maintenance operations:
- Syncing app details (`contactEmail`) from `store/metadata/common.json`
- Pruning empty shell draft releases from specified release tracks

Uses only Python 3 standard library plus the shared credential discovery,
OAuth JWT signing, and bounded HTTPS transport in `store_listing.sync_store_listing`.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from store_listing.sync_store_listing import (
    GooglePlayCredentials,
    GooglePlaySync,
    HttpTransport,
    StoreHttpError,
    StoreSyncError,
    _load_json_object_file,
    _validate_android_package,
    default_http_transport,
    discover_google_play_credentials,
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TRACK_RE = re.compile(r"^[A-Za-z0-9:_-]{1,64}$")
PLACEHOLDER_RE = re.compile(r"(?:PENDING_[A-Z0-9_]+|<[A-Z0-9_]+>)")

ALLOWED_EMPTY_DRAFT_KEYS = frozenset({"status", "versionCodes", "name", "releaseNotes"})
DETAIL_FIELDS = ("defaultLanguage", "contactWebsite", "contactEmail", "contactPhone")
COMMIT_BEHAVIOR_QUERIES: dict[str, str] = {
    "error_if_in_review": "?changesInReviewBehavior=ERROR_IF_IN_REVIEW",
    "supersede_in_review": "?changesInReviewBehavior=CANCEL_IF_IN_REVIEW",
    "not_sent_for_review": "?changesNotSentForReview=true",
}


@dataclass(frozen=True)
class PlayMaintenanceSpec:
    android_package: str
    contact_email: str | None
    prune_empty_draft_tracks: tuple[str, ...]


def _validate_email(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StoreSyncError(f"{field} must be a non-empty email string")
    email = value.strip()
    if len(email) > 254:
        raise StoreSyncError(f"{field} exceeds 254 characters: {email!r}")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in email):
        raise StoreSyncError(f"{field} contains control characters")
    if PLACEHOLDER_RE.search(email):
        raise StoreSyncError(f"{field} contains an unresolved placeholder: {email!r}")
    if not EMAIL_RE.fullmatch(email):
        raise StoreSyncError(f"{field} is not a valid email address: {email!r}")
    return email


def _validate_tracks(tracks: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in tracks:
        if not isinstance(raw, str) or not TRACK_RE.fullmatch(raw.strip()):
            raise StoreSyncError(f"Invalid Google Play track name: {raw!r}")
        track = raw.strip()
        if track not in seen:
            seen.add(track)
            ordered.append(track)
    return tuple(ordered)


def load_play_maintenance_spec(
    repo_root: Path,
    *,
    explicit_package: str | None = None,
    sync_contact_email: bool = False,
    explicit_contact_email: str | None = None,
    prune_tracks: list[str] | tuple[str, ...] = (),
) -> PlayMaintenanceSpec:
    if sync_contact_email and explicit_contact_email is not None:
        raise StoreSyncError(
            "Choose either --sync-contact-email or --contact-email, not both"
        )

    need_common = explicit_package is None or sync_contact_email
    common_doc: dict[str, Any] | None = None
    common_path = repo_root / "store" / "metadata" / "common.json"
    if need_common:
        if not common_path.is_file():
            raise StoreSyncError(f"Missing store metadata file: {common_path}")
        common_doc = _load_json_object_file(common_path)

    if explicit_package is not None:
        android_package = _validate_android_package(
            explicit_package, context="--android-package"
        )
    else:
        assert common_doc is not None
        android_package = _validate_android_package(
            common_doc.get("androidApplicationId"),
            context=f"androidApplicationId in {common_path}",
        )

    contact_email: str | None = None
    if explicit_contact_email is not None:
        contact_email = _validate_email(explicit_contact_email, field="--contact-email")
    elif sync_contact_email:
        assert common_doc is not None
        contacts = common_doc.get("contacts")
        if not isinstance(contacts, dict):
            raise StoreSyncError(f"Missing contacts object in {common_path}")
        contact_email = _validate_email(
            contacts.get("supportEmail"),
            field=f"contacts.supportEmail in {common_path}",
        )

    validated_tracks = _validate_tracks(prune_tracks)
    if contact_email is None and not validated_tracks:
        raise StoreSyncError(
            "Specify at least one operation: --sync-contact-email, --contact-email EMAIL, "
            "or --prune-empty-drafts TRACK"
        )

    return PlayMaintenanceSpec(
        android_package=android_package,
        contact_email=contact_email,
        prune_empty_draft_tracks=validated_tracks,
    )


def is_empty_draft_release(release: dict[str, Any]) -> bool:
    """Return True only when a release is an empty shell draft with no artifacts,
    name, release notes, or extra rollout fields."""
    if not isinstance(release, dict):
        return False
    if release.get("status") != "draft":
        return False
    if not set(release.keys()).issubset(ALLOWED_EMPTY_DRAFT_KEYS):
        return False
    if release.get("versionCodes") or []:
        return False
    if str(release.get("name") or "").strip():
        return False
    if release.get("releaseNotes") or []:
        return False
    return True


class GooglePlayMaintenance:
    def __init__(
        self,
        *,
        credentials: GooglePlayCredentials,
        package_name: str,
        transport: HttpTransport = default_http_transport,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
        api_base_url: str = "https://androidpublisher.googleapis.com",
    ) -> None:
        self._log = log
        self._play = GooglePlaySync(
            credentials=credentials,
            package_name=package_name,
            transport=transport,
            clock=clock,
            sleep=sleep,
            log=log,
            api_base_url=api_base_url,
        )

    @property
    def package_name(self) -> str:
        return self._play.package_name

    def run(
        self,
        spec: PlayMaintenanceSpec,
        *,
        mode: str,
        commit_behavior: str = "error_if_in_review",
    ) -> bool:
        if mode not in ("dry-run", "apply", "verify"):
            raise StoreSyncError(f"Unsupported mode: {mode!r}")
        if commit_behavior not in COMMIT_BEHAVIOR_QUERIES:
            raise StoreSyncError(f"Unsupported commit_behavior: {commit_behavior!r}")
        if spec.android_package != self._play.package_name:
            raise StoreSyncError(
                f"Spec package {spec.android_package!r} does not match client package "
                f"{self._play.package_name!r}"
            )

        edit_id = self._play._create_edit()
        retained = False
        unwinding = False
        mutations = 0
        in_sync = True
        try:
            if mode in ("dry-run", "apply"):
                listings_doc = (
                    self._play._json_request(
                        "GET",
                        f"/androidpublisher/v3/applications/{self._play.package_name}"
                        f"/edits/{edit_id}/listings",
                    )
                    or {}
                )
                listings = listings_doc.get("listings")
                if listings is None:
                    listings = []
                if not isinstance(listings, list):
                    raise StoreSyncError(
                        f"GooglePlay GET /edits/{edit_id}/listings returned malformed listings"
                    )
                self._log(
                    f"  [guard] Edit {edit_id} snapshot contains {len(listings)} store listing locale(s)"
                )

            if spec.contact_email is not None:
                details_path = (
                    f"/androidpublisher/v3/applications/{self._play.package_name}"
                    f"/edits/{edit_id}/details"
                )
                details = self._play._json_request("GET", details_path) or {}
                current_email = details.get("contactEmail")
                if mode == "verify":
                    if current_email != spec.contact_email:
                        self._log(
                            f"  [details] MISMATCH contactEmail: remote={current_email!r} "
                            f"!= expected={spec.contact_email!r}"
                        )
                        in_sync = False
                    else:
                        self._log(f"  [details] contactEmail={current_email!r}: OK")
                else:
                    if current_email == spec.contact_email:
                        self._log(
                            f"  [details] contactEmail already {current_email!r} (no change)"
                        )
                    else:
                        payload = {
                            k: details[k] for k in DETAIL_FIELDS if k in details
                        }
                        payload["contactEmail"] = spec.contact_email
                        self._play._json_request("PUT", details_path, payload=payload)
                        mutations += 1
                        self._log(
                            f"  [details] Staged contactEmail: {current_email!r} "
                            f"-> {spec.contact_email!r}"
                        )

            for track in spec.prune_empty_draft_tracks:
                track_path = (
                    f"/androidpublisher/v3/applications/{self._play.package_name}"
                    f"/edits/{edit_id}/tracks/{urllib.parse.quote(track, safe='')}"
                )
                track_doc = self._play._json_request("GET", track_path) or {}
                releases = track_doc.get("releases")
                if releases is None:
                    releases = []
                if not isinstance(releases, list) or not all(
                    isinstance(r, dict) for r in releases
                ):
                    raise StoreSyncError(
                        f"GooglePlay track {track!r} returned malformed releases"
                    )
                empty_drafts = [r for r in releases if is_empty_draft_release(r)]
                kept_releases = [r for r in releases if not is_empty_draft_release(r)]
                if mode == "verify":
                    if empty_drafts:
                        self._log(
                            f"  [track:{track}] MISMATCH: {len(empty_drafts)} empty draft "
                            f"release(s) still present"
                        )
                        in_sync = False
                    else:
                        self._log(
                            f"  [track:{track}] 0 empty draft(s), {len(kept_releases)} "
                            f"non-empty release(s): OK"
                        )
                else:
                    if not empty_drafts:
                        self._log(
                            f"  [track:{track}] 0 empty draft(s) ({len(kept_releases)} "
                            f"release(s) intact; no change)"
                        )
                    else:
                        self._play._json_request(
                            "PUT",
                            track_path,
                            payload={"track": track, "releases": kept_releases},
                        )
                        mutations += 1
                        self._log(
                            f"  [track:{track}] Staged removal of {len(empty_drafts)} "
                            f"empty draft(s), keeping {len(kept_releases)} release(s)"
                        )

            if mode == "verify":
                if in_sync:
                    self._log("GOOGLE_PLAY_MAINTENANCE_VERIFY=PASS")
                    return True
                self._log("GOOGLE_PLAY_MAINTENANCE_VERIFY=FAIL")
                return False

            if mode == "dry-run":
                if mutations > 0:
                    self._play._json_request(
                        "POST",
                        f"/androidpublisher/v3/applications/{self._play.package_name}"
                        f"/edits/{edit_id}:validate",
                    )
                self._log(
                    f"GOOGLE_PLAY_MAINTENANCE_DRY_RUN=PASS (edit {edit_id}, "
                    f"{mutations} staged change(s), discarded)"
                )
                return True

            # mode == "apply"
            if mutations == 0:
                self._log("GOOGLE_PLAY_MAINTENANCE_APPLY=NOOP (0 changes needed)")
            else:
                self._play._json_request(
                    "POST",
                    f"/androidpublisher/v3/applications/{self._play.package_name}"
                    f"/edits/{edit_id}:validate",
                )
                query = COMMIT_BEHAVIOR_QUERIES[commit_behavior]
                self._play._json_request(
                    "POST",
                    f"/androidpublisher/v3/applications/{self._play.package_name}"
                    f"/edits/{edit_id}:commit{query}",
                )
                retained = True
                self._log(
                    f"GOOGLE_PLAY_MAINTENANCE_APPLY=PASS (edit {edit_id} committed, "
                    f"{mutations} change(s))"
                )
        except BaseException:
            unwinding = True
            raise
        finally:
            if not retained:
                self._play._delete_edit_best_effort(edit_id, unwinding=unwinding)

        return self.run(spec, mode="verify")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate and run safe Google Play Console maintenance operations "
            "(details.contactEmail sync and empty draft release pruning)."
        )
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Path to the app repository containing store/metadata/common.json (default: .)",
    )
    parser.add_argument(
        "--mode",
        choices=("check", "dry-run", "apply", "verify"),
        default="check",
        help="check (offline), dry-run (validate + discard edit), apply (commit + verify), or verify (read-only)",
    )
    parser.add_argument(
        "--android-package",
        default=None,
        help="Override Android application ID (defaults to store/metadata/common.json androidApplicationId)",
    )

    email_group = parser.add_mutually_exclusive_group()
    email_group.add_argument(
        "--sync-contact-email",
        action="store_true",
        help="Sync details.contactEmail from store/metadata/common.json contacts.supportEmail",
    )
    email_group.add_argument(
        "--contact-email",
        default=None,
        help="Explicitly set details.contactEmail instead of reading contacts.supportEmail",
    )

    parser.add_argument(
        "--prune-empty-drafts",
        action="append",
        default=[],
        metavar="TRACK",
        help="Prune empty shell draft releases from the specified Google Play track (repeatable)",
    )
    parser.add_argument(
        "--secrets-dir",
        default=None,
        help="Directory holding Google Play service account JSON (or set STORE_SECRETS_DIR)",
    )
    parser.add_argument(
        "--play-service-account",
        default=None,
        help="Explicit path to Google Play service account JSON",
    )

    commit_group = parser.add_mutually_exclusive_group()
    commit_group.add_argument(
        "--play-send-for-review",
        action="store_true",
        help="Commit with changesInReviewBehavior=ERROR_IF_IN_REVIEW (default for --mode apply)",
    )
    commit_group.add_argument(
        "--play-supersede-in-review",
        action="store_true",
        help="Commit with changesInReviewBehavior=CANCEL_IF_IN_REVIEW to supersede an in-review edit",
    )
    commit_group.add_argument(
        "--play-commit",
        action="store_true",
        help="Commit with changesNotSentForReview=true (leave sending for review to Play Console)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        repo_root = Path(args.repo_root).expanduser().resolve()
        spec = load_play_maintenance_spec(
            repo_root,
            explicit_package=args.android_package,
            sync_contact_email=args.sync_contact_email,
            explicit_contact_email=args.contact_email,
            prune_tracks=args.prune_empty_drafts,
        )

        ops: list[str] = []
        if spec.contact_email is not None:
            ops.append(f"contactEmail={spec.contact_email}")
        if spec.prune_empty_draft_tracks:
            ops.append(
                f"pruneEmptyDrafts={','.join(spec.prune_empty_draft_tracks)}"
            )
        print(f"[check] {spec.android_package}: {', '.join(ops)}")
        if args.mode == "check":
            print("[check] OK")
            return 0

        if args.play_supersede_in_review:
            commit_behavior = "supersede_in_review"
        elif args.play_commit:
            commit_behavior = "not_sent_for_review"
        else:
            commit_behavior = "error_if_in_review"

        secrets_env = args.secrets_dir or os.environ.get("STORE_SECRETS_DIR")
        secrets_dir = Path(secrets_env).expanduser() if secrets_env else None
        gp_creds = discover_google_play_credentials(
            secrets_dir=secrets_dir,
            explicit_path=args.play_service_account,
        )
        maint = GooglePlayMaintenance(
            credentials=gp_creds,
            package_name=spec.android_package,
        )
        ok = maint.run(spec, mode=args.mode, commit_behavior=commit_behavior)
        return 0 if ok else 1
    except (StoreHttpError, StoreSyncError) as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
