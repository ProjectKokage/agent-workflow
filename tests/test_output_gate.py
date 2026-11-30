import importlib.util
import json
import os
import subprocess
import sys
import unittest

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(REPO_DIR, "templates", "output-gate-stop.py")

spec = importlib.util.spec_from_file_location("output_gate_stop", SCRIPT_PATH)
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)


class OutputGateTest(unittest.TestCase):
    def test_blocks_bare_gcloud_in_shell_fence_when_profile_configured(self) -> None:
        reply = "Please log in:\n```sh\ngcloud auth login dev@example.test\n```"
        hits = mod.check_handoff_markdown(reply, cloud_profile="work-cfg")
        self.assertEqual([h["rule"] for h in hits], ["G1:bare-gcloud-handoff"])

    def test_blocks_wrong_profile_on_gcloud(self) -> None:
        reply = "```bash\nCLOUDSDK_ACTIVE_CONFIG_NAME=other gcloud projects list\n```"
        hits = mod.check_handoff_markdown(reply, cloud_profile="work-cfg")
        self.assertEqual([h["rule"] for h in hits], ["G1:bare-gcloud-handoff"])

    def test_allows_prefixed_and_exported_gcloud(self) -> None:
        reply_prefix = "```sh\nCLOUDSDK_ACTIVE_CONFIG_NAME=work-cfg gcloud auth login dev@example.test\n```"
        reply_export = "```sh\nexport CLOUDSDK_ACTIVE_CONFIG_NAME=work-cfg\ngcloud run services list\n```"
        self.assertEqual(mod.check_handoff_markdown(reply_prefix, cloud_profile="work-cfg"), [])
        self.assertEqual(mod.check_handoff_markdown(reply_export, cloud_profile="work-cfg"), [])

    def test_skips_gcloud_rule_when_no_profile_configured(self) -> None:
        reply = "```sh\ngcloud projects list\n```"
        self.assertEqual(mod.check_handoff_markdown(reply, cloud_profile=""), [])

    def test_blocks_macos_pkill_flag_after_pattern(self) -> None:
        reply = "```sh\npkill -f 'tools/dev_server.py' -U \"$(id -u)\"\n```"
        hits = mod.check_handoff_markdown(reply)
        self.assertEqual([h["rule"] for h in hits], ["G2a:pkill-flag-after-pattern"])

    def test_allows_safe_macos_pkill_order(self) -> None:
        reply = "```sh\npgrep -lf 'tools/dev_server.py'\npkill -U \"$(id -u)\" -f 'tools/dev_server.py'\n```"
        self.assertEqual(mod.check_handoff_markdown(reply), [])

    def test_blocks_lsof_tcp_kill_without_listen_filter(self) -> None:
        reply = "```sh\nlsof -ti tcp:8080 | xargs kill\n```"
        hits = mod.check_handoff_markdown(reply)
        self.assertEqual([h["rule"] for h in hits], ["G2b:lsof-missing-listen-filter"])

    def test_allows_lsof_with_listen_filter(self) -> None:
        reply = "```sh\nlsof -ti tcp:8080 -sTCP:LISTEN | xargs kill\n```"
        self.assertEqual(mod.check_handoff_markdown(reply), [])

    def test_blocks_destructive_git_flags_in_runnable_fence(self) -> None:
        for cmd in (
            "```sh\ngit commit --no-verify -m 'tmp'\n```",
            "```sh\ngit push -f origin feat\n```",
            "```sh\ngit reset --hard HEAD~1\n```",
        ):
            hits = mod.check_handoff_markdown(cmd)
            self.assertEqual([h["rule"] for h in hits], ["G3:destructive-git-flag-handoff"], cmd)

    def test_ignores_prose_and_non_shell_fences(self) -> None:
        reply = (
            "Avoid bare `gcloud auth login`, `pkill -f foo -U 501`, or `git commit --no-verify`.\n"
            "```json\n{\"deny\": [\"Bash(git*reset --hard*)\"]}\n```\n"
            "```diff\n- gcloud run deploy\n```\n"
        )
        self.assertEqual(mod.check_handoff_markdown(reply, cloud_profile="work-cfg"), [])

    def test_cli_hook_json_stdin_mode(self) -> None:
        payload = json.dumps({"last_assistant_message": "```sh\ngcloud auth login\n```"})
        proc = subprocess.run(
            [sys.executable, SCRIPT_PATH, "--hook-json", "--cloud-profile", "work-cfg"],
            input=payload,
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("G1:bare-gcloud-handoff", out["reason"])


if __name__ == "__main__":
    unittest.main()
