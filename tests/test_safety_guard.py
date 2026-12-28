#!/usr/bin/env python3
"""Unit tests for .agents/hooks/safety_guard.py."""

import json
import subprocess
import sys
import unittest
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
GUARD = WORKSPACE / ".agents" / "hooks" / "safety_guard.py"


def run_guard(payload: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, f"Hook must exit 0, got {proc.returncode}: {proc.stderr}"
    return json.loads(proc.stdout)


def bash_payload(cmd: str) -> dict:
    return {
        "hookEventName": "PreToolUse",
        "workspacePaths": [str(WORKSPACE)],
        "cwd": str(WORKSPACE),
        "toolCall": {
            "id": "t1",
            "name": "run_command",
            "args": {"CommandLine": cmd},
        },
    }


def write_payload(path: str) -> dict:
    return {
        "hookEventName": "PreToolUse",
        "workspacePaths": [str(WORKSPACE)],
        "cwd": str(WORKSPACE),
        "toolCall": {
            "id": "t2",
            "name": "write_file",
            "args": {"Path": path},
        },
    }


class TestSafetyGuard(unittest.TestCase):
    def test_allows_readonly_commands(self) -> None:
        for cmd in [
            "ls -la ~/Desktop",
            "python3 scan.py --roots ~ /Volumes/Backup",
            "mdls ~/Desktop/test.pdf",
            "python3 apply_plan.py --dry-run",
        ]:
            res = run_guard(bash_payload(cmd))
            self.assertEqual(res, {}, f"Should allow: {cmd}")

    def test_blocks_deletions(self) -> None:
        for cmd in [
            "rm -rf ~/Desktop/old",
            "rm file.txt",
            "unlink ~/Desktop/a.png",
            "find ~/Downloads -name '*.dmg' -delete",
            "rsync -av --delete ~/a /Volumes/HDD/a",
            "python3 -c \"import os; os.remove('/tmp/x')\"",
            "python3 -c \"import shutil; shutil.rmtree('/tmp/x')\"",
            "trash ~/Downloads/old.zip",
        ]:
            res = run_guard(bash_payload(cmd))
            self.assertEqual(res.get("decision"), "deny", f"Should deny: {cmd}")

    def test_blocks_protected_macos_paths(self) -> None:
        for cmd in [
            "ls ~/Library/Application Support",
            "cat ~/.ssh/id_ed25519",
            "ls /Volumes/Backup/Backups.backupdb",
            "ls /System/Library",
        ]:
            res = run_guard(bash_payload(cmd))
            self.assertEqual(res.get("decision"), "deny", f"Should deny: {cmd}")

    def test_blocks_direct_mv_outside_workspace(self) -> None:
        for cmd in [
            "mv ~/Desktop/a.psd ~/Documents/a.psd",
            "mv /Volumes/HDD/old /Volumes/HDD/new",
            "ditto ~/Projects /Volumes/HDD/Projects",
        ]:
            res = run_guard(bash_payload(cmd))
            self.assertEqual(res.get("decision"), "deny", f"Should deny: {cmd}")

    def test_force_ask_on_execute_and_nested_shell(self) -> None:
        for cmd in [
            "python3 apply_plan.py --execute",
            "python3 apply_plan.py --execute --yes",
            "python3 rollback.py --execute",
            "sh -c 'echo hi'",
            "osascript -e 'display dialog \"hi\"'",
        ]:
            res = run_guard(bash_payload(cmd))
            self.assertEqual(res.get("decision"), "force_ask", f"Should force_ask: {cmd}")

    def test_write_file_boundaries(self) -> None:
        self.assertEqual(run_guard(write_payload(str(WORKSPACE / "inventory.json"))), {})
        self.assertEqual(
            run_guard(write_payload("/Users/someone/Desktop/file.txt")).get("decision"),
            "deny",
        )
        # Even if extra directories are added via --add-dir in workspacePaths, writes stay locked to PROJECT_ROOT
        extra_ws_payload = write_payload("/Volumes/DesignHDD/file.txt")
        extra_ws_payload["workspacePaths"] = [str(WORKSPACE), "/Volumes/DesignHDD"]
        self.assertEqual(run_guard(extra_ws_payload).get("decision"), "deny")
        self.assertEqual(
            run_guard(write_payload(str(WORKSPACE / ".agents" / "hooks.json"))).get("decision"),
            "force_ask",
        )

    def test_fail_closed_on_invalid_json(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(GUARD)],
            input="{not-valid-json",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout).get("decision"), "deny")


if __name__ == "__main__":
    unittest.main()
