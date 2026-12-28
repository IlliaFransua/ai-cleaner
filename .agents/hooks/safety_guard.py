#!/usr/bin/env python3
"""Deterministic PreToolUse safety guard for Antigravity (agy) on macOS.

Enforces Read-Only defaults, blocks all deletion commands/APIs, protects
macOS system/sensitive paths, restricts direct file writes to the workspace,
and requires explicit per-call confirmation for migration execution scripts.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any


WRITE_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

# Always block direct writes outside ai-cleaner workspace root
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Hard-blocked deletion and destructive command patterns
DESTRUCTIVE_PATTERNS: list[tuple[str, str]] = [
    (r"(?:^|[;&|(\s`])(?:/bin/|/usr/bin/)?rm(?:\s|$)", "Deletion via 'rm' is forbidden. Use _REVIEW_TRASH/ in migration_plan.json."),
    (r"(?:^|[;&|(\s`])(?:/bin/|/usr/bin/)?(?:unlink|rmdir|srm|shred|trash)(?:\s|$)", "File deletion commands are forbidden."),
    (r"\bfind\b[^\n;|&]*\s-delete\b", "'find -delete' is forbidden."),
    (r"\brsync\b[^\n;|&]*\s(?:--delete\S*|--remove-source-files)\b", "Destructive rsync flags are forbidden."),
    (r"\bgit\s+(?:clean|reset\s+--hard)\b", "Destructive git commands are forbidden."),
    (r"\bdiskutil\s+erase\w*\b", "diskutil erase is forbidden."),
    (r"\btmutil\s+delete\w*\b", "tmutil delete is forbidden."),
    (r"\b(?:os\.remove|os\.unlink|os\.rmdir|os\.removedirs|shutil\.rmtree|\.unlink\s*\()\b", "Python file deletion APIs are forbidden."),
    (r"\b(?:fs\.rm|fs\.rmSync|fs\.unlink|fs\.unlinkSync|rimraf)\b", "Node.js file deletion APIs are forbidden."),
    (r"\bosascript\b[^\n]*\bdelete\b", "AppleScript deletion is forbidden."),
]

# Protected macOS system, credential, and backup paths
PROTECTED_PATH_PATTERNS: list[tuple[str, str]] = [
    (r"(?:~|\$HOME|\$\{HOME\}|/Users/[^/\s]+)/Library(?:/|\s|$|['\"])", "Access to ~/Library is blocked."),
    (r"(?:~|\$HOME|\$\{HOME\}|/Users/[^/\s]+)/\.(?:ssh|gnupg|aws|Trash)(?:/|\s|$|['\"])", "Access to sensitive hidden directories (~/.ssh, ~/.gnupg, ~/.aws, ~/.Trash) is blocked."),
    (r"(?:^|[\s'\"/])(?:Backups\.backupdb|\.MobileBackups|\.timemachine)(?:/|\s|$|['\"])", "Access to Time Machine backups is blocked."),
    (r"(?:^|[\s'\"])/(?:System|Library/Keychains|private/var/db)(?:/|\s|$|['\"])", "Access to protected macOS system paths is blocked."),
]

# Direct shell mutations that must go through apply_plan.py when touching outside workspace
SHELL_MUTATION_CMD_RE = re.compile(
    r"(?:^|[;&|(\s`])(?:/bin/|/usr/bin/)?(?:mv|ditto|rsync|chmod|chown|chflags|xattr\s+-[dw])(?:\s|$)"
)

# Commands that always prompt the user (never cached via Always Allow)
FORCE_ASK_PATTERNS: list[tuple[str, str]] = [
    (r"\b(?:apply_plan|rollback)\.py\b[^\n]*--execute\b", "Executing file migration or rollback requires explicit per-run user confirmation."),
    (r"(?:^|[;&|(\s`])(?:sh|bash|zsh)\s+-c\b", "Nested shell invocation ('sh -c') requires explicit confirmation."),
    (r"(?:^|[;&|(\s`])eval\b", "Dynamic shell 'eval' requires explicit confirmation."),
    (r"(?:^|[;&|(\s`])osascript\b", "AppleScript execution requires explicit confirmation."),
]


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(0)


def deny(reason: str) -> None:
    emit({"decision": "deny", "reason": f"[safety_guard] {reason}"})


def force_ask(reason: str) -> None:
    emit({"decision": "force_ask", "reason": f"[safety_guard] {reason}"})


def allow() -> None:
    emit({})


def is_subpath(target: Path, root: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def get_allowed_write_roots(payload: dict[str, Any]) -> list[Path]:
    # Strictly lock writes to ai-cleaner project root (never to --add-dir roots like ~ or /Volumes)
    roots: list[Path] = [Path(os.path.realpath(PROJECT_ROOT))]
    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir:
        roots.append(Path(os.path.realpath(os.path.expanduser(artifact_dir))))
    return roots


def check_write_tool(payload: dict[str, Any], args: dict[str, Any]) -> None:
    raw_path = args.get("Path") or args.get("TargetFile") or args.get("path") or ""
    if not isinstance(raw_path, str) or not raw_path.strip():
        deny("Write/edit tool called without a valid target path.")

    target = Path(os.path.realpath(os.path.expanduser(raw_path)))
    roots = get_allowed_write_roots(payload)
    if not roots:
        deny("Cannot determine workspace root; blocking write.")

    if not any(is_subpath(target, root) for root in roots):
        deny(f"Writing outside workspace is blocked: {target}")

    # Prevent silent tampering with the guard itself
    parts = target.parts
    if ".agents" in parts and (target.name == "hooks.json" or "hooks" in parts):
        force_ask(f"Modifying safety hook configuration requires confirmation: {target}")

    allow()


def check_run_command(payload: dict[str, Any], args: dict[str, Any]) -> None:
    cmd = args.get("CommandLine") or args.get("command") or ""
    if not isinstance(cmd, str):
        deny("Invalid CommandLine argument.")

    for pattern, reason in DESTRUCTIVE_PATTERNS:
        if re.search(pattern, cmd):
            deny(reason)

    for pattern, reason in PROTECTED_PATH_PATTERNS:
        if re.search(pattern, cmd):
            deny(reason)

    if SHELL_MUTATION_CMD_RE.search(cmd):
        # Block any shell move/sync/chmod touching paths outside workspace
        if re.search(r"(?:~|\$HOME|\$\{HOME\}|/Users/|/Volumes/|\.\.)", cmd):
            deny(
                "Direct shell move/sync/attribute changes outside workspace are blocked. "
                "Generate migration_plan.json and run apply_plan.py instead."
            )
        force_ask("Shell file-mutation command requires explicit confirmation.")

    # Block shell redirections writing outside workspace
    if re.search(r"(?:>>?)\s*(?:~|\$HOME|\$\{HOME\}|/Users/|/Volumes/|/(?!tmp/|dev/null))", cmd):
        deny("Shell output redirection outside workspace is blocked.")

    for pattern, reason in FORCE_ASK_PATTERNS:
        if re.search(pattern, cmd):
            force_ask(reason)

    allow()


def main() -> None:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            deny("Empty hook payload received (fail-closed).")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            deny("Malformed hook payload (fail-closed).")

        tool_call = payload.get("toolCall") or {}
        tool_name = str(tool_call.get("name") or "")
        args = tool_call.get("args") or {}
        if not isinstance(args, dict):
            deny("Malformed toolCall.args (fail-closed).")

        if tool_name == "run_command":
            check_run_command(payload, args)
        elif tool_name in WRITE_TOOLS:
            check_write_tool(payload, args)
        else:
            allow()
    except Exception as exc:
        deny(f"Internal error (fail-closed): {exc}")


if __name__ == "__main__":
    main()
