#!/usr/bin/env python3
"""Optional host-level Output Gate (Pre-Handoff check for Stop hooks or CLI).

Inspects runnable Markdown code fences in an agent's final reply before handing
commands to a human operator. Leaves prose and non-shell blocks (`json`, `diff`,
`yaml`, etc.) untouched to avoid false positives.

Usage examples:
  # Check a markdown draft file (exits 1 if violations are found)
  python3 templates/output-gate-stop.py --text-file reply.md --cloud-profile my-profile

  # Claude Code Stop hook mode (reads stdin JSON, prints decision JSON, exits 0)
  OUTPUT_GATE_CLOUD_PROFILE=my-profile python3 templates/output-gate-stop.py --hook-json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

FENCE_RE = re.compile(r"```([^\n]*)\n(.*?)```", re.DOTALL)
SHELL_LANGS = {"", "sh", "bash", "zsh", "shell", "console"}
SEGMENT_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\|)\s*|\n")
GCLOUD_INVOKE = re.compile(
    r"(?:^[\s(]*|-c\s+[\"']\s*|[`(]\s*|\$\(\s*|\b(?:then|do|else|xargs|exec|command|time|env)\s+)"
    r"((?:[A-Za-z_]\w*=\S*\s+)*)gcloud(?=\s|$)"
)
PKILL_PATTERN_THEN_FLAG = re.compile(
    r"\b(?:pkill|pgrep)\b[^\n]*?\s-[a-zA-Z]*f\s+"
    r"(?:'[^']*'|\"[^\"]+\"|[^\s\"'-]\S*)\s+-[A-Za-z]"
)
DESTRUCTIVE_GIT = re.compile(
    r"\bgit\b[^\n;|&]*(?:--no-verify|--force\b|\breset\s+--hard\b"
    r"|\bpush\b[^\n;|&]*\s-[a-zA-Z]*f\b|\bclean\b[^\n;|&]*\s-[a-zA-Z]*f\b)"
)


def _extract_reply_text(raw: str) -> str:
    stripped = raw.strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            if isinstance(data, dict):
                for key in ("last_assistant_message", "reply", "content", "message", "text"):
                    val = data.get(key)
                    if isinstance(val, str):
                        return val
                return ""
        except json.JSONDecodeError:
            pass
    return raw


def check_handoff_markdown(
    reply_text: str,
    cloud_profile: str | None = None,
) -> list[dict[str, str]]:
    """Return structured handoff violations found inside runnable Markdown fences."""
    profile = (cloud_profile if cloud_profile is not None else os.environ.get("OUTPUT_GATE_CLOUD_PROFILE", "")).strip()
    violations: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(rule: str, detail: str) -> None:
        if rule not in seen:
            seen.add(rule)
            violations.append({"rule": rule, "detail": detail})

    exported_re = (
        re.compile(rf"\bexport\s+CLOUDSDK_ACTIVE_CONFIG_NAME=([\"']?){re.escape(profile)}\1(?=\s|;|$)")
        if profile
        else None
    )
    bound_re = (
        re.compile(rf"\bCLOUDSDK_ACTIVE_CONFIG_NAME=([\"']?){re.escape(profile)}\1(?=\s|$)")
        if profile
        else None
    )

    for lang, body in FENCE_RE.findall(reply_text):
        if lang.strip().lower() not in SHELL_LANGS:
            continue

        cfg_exported = False
        has_kill = bool(re.search(r"\bkill\b", body))

        for raw_seg in SEGMENT_SPLIT.split(body):
            seg = raw_seg.strip()
            if not seg or seg.startswith("#"):
                continue

            if exported_re and exported_re.search(seg):
                cfg_exported = True

            if profile and bound_re:
                m = GCLOUD_INVOKE.search(seg)
                if m and not cfg_exported and not bound_re.search(m.group(1)):
                    add(
                        "G1:bare-gcloud-handoff",
                        f"gcloud invocation in code fence omits CLOUDSDK_ACTIVE_CONFIG_NAME={profile}.",
                    )

            if PKILL_PATTERN_THEN_FLAG.search(seg):
                add(
                    "G2a:pkill-flag-after-pattern",
                    "macOS pkill/pgrep ignores flags after -f <pattern>; put options such as -U before -f.",
                )

            if "lsof" in seg and re.search(r"tcp:", seg, re.IGNORECASE) and has_kill and "-sTCP:LISTEN" not in seg:
                add(
                    "G2b:lsof-missing-listen-filter",
                    "lsof tcp: piped to kill without -sTCP:LISTEN can terminate connected client browsers/apps.",
                )

            if DESTRUCTIVE_GIT.search(seg):
                add(
                    "G3:destructive-git-flag-handoff",
                    "Code fence hands out a destructive or hook-bypassing git flag (--no-verify / --force / reset --hard).",
                )

    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-handoff Markdown command Output Gate.")
    parser.add_argument("--text-file", help="Path to markdown reply file to inspect.")
    parser.add_argument("--text", help="Inline markdown reply string to inspect.")
    parser.add_argument("--cloud-profile", default=None, help="Required CLOUDSDK_ACTIVE_CONFIG_NAME profile.")
    parser.add_argument(
        "--hook-json",
        action="store_true",
        help="Emit Stop-hook compatible JSON decision and exit 0 even when blocking.",
    )
    args = parser.parse_args(argv)

    if args.text is not None:
        reply_text = args.text
    elif args.text_file is not None:
        with open(args.text_file, "r", encoding="utf-8") as f:
            reply_text = f.read()
    else:
        reply_text = _extract_reply_text(sys.stdin.read())

    violations = check_handoff_markdown(reply_text, cloud_profile=args.cloud_profile)
    if not violations:
        return 0

    reason = "; ".join(f"{v['rule']}: {v['detail']}" for v in violations)
    print(json.dumps({"decision": "block", "reason": reason, "violations": violations}, ensure_ascii=False))
    return 0 if args.hook_json else 1


if __name__ == "__main__":
    raise SystemExit(main())
