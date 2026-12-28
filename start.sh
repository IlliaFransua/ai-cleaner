#!/usr/bin/env bash
# Single-directory macOS launcher for AI-Cleaner with Antigravity (agy).
# Usage:
#   ./start.sh                 # interactive menu + auto-start Wave 1
#   ./start.sh .               # clean current directory
#   ./start.sh ~               # clean home folder
#   ./start.sh /Volumes/MyDisk # clean external drive or any folder
#   ./start.sh --no-auto ...   # open agy without initial auto-prompt
set -euo pipefail

CALLER_PWD="$(pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/config.json"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 not found. Install Xcode Command Line Tools: xcode-select --install"
  exit 1
fi

if ! command -v agy >/dev/null 2>&1; then
  echo "Error: agy CLI not found in PATH."
  exit 1
fi

AUTO_START=1
TARGET_ARG=""
for arg in "$@"; do
  if [[ "$arg" == "--no-auto" ]]; then
    AUTO_START=0
  elif [[ -z "$TARGET_ARG" ]]; then
    TARGET_ARG="$arg"
  fi
done

TARGET_DIR="$(python3 - "$CONFIG_FILE" "$SCRIPT_DIR" "$CALLER_PWD" "$TARGET_ARG" <<'PY'
import json
import os
import subprocess
import sys
from pathlib import Path

config_path = Path(sys.argv[1])
script_dir = Path(os.path.realpath(sys.argv[2]))
caller_pwd = Path(os.path.realpath(sys.argv[3]))
target_arg = sys.argv[4].strip()


def resolve_user_path(raw: str) -> Path:
    if raw == ".":
        return caller_pwd
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = caller_pwd / p
    return Path(os.path.realpath(p))


if target_arg:
    target = resolve_user_path(target_arg)
else:
    options: list[tuple[str, Path]] = []
    home = Path(os.path.realpath(os.path.expanduser("~")))
    options.append((f"Home folder ({home})", home))

    if caller_pwd != script_dir and caller_pwd != home:
        options.append((f"Current folder ({caller_pwd})", caller_pwd))

    volumes_root = Path("/Volumes")
    if volumes_root.is_dir():
        for entry in sorted(volumes_root.iterdir(), key=lambda p: p.name.lower()):
            if entry.name.startswith("."):
                continue
            if entry.is_symlink() and os.path.realpath(entry) == "/":
                continue
            if entry.name in {"Macintosh HD", "Macintosh HD - Data", "Recovery", "Preboot", "VM", "Update"}:
                continue
            if entry.is_dir():
                size_info = ""
                try:
                    out = subprocess.check_output(["df", "-h", str(entry)], text=True, stderr=subprocess.DEVNULL)
                    lines = [l for l in out.splitlines() if l.strip()]
                    if len(lines) >= 2:
                        cols = lines[-1].split()
                        if len(cols) >= 4:
                            size_info = f" — {cols[1]} total, {cols[3]} free"
                except Exception:
                    pass
                options.append((f"External drive: {entry}{size_info}", Path(os.path.realpath(entry))))

    print("\n=== AI-Cleaner: which folder should we organize? ===", file=sys.stderr)
    for idx, (label, _path) in enumerate(options, 1):
        print(f"  [{idx}] {label}", file=sys.stderr)
    print("  [m] Enter path manually", file=sys.stderr)

    choice = input("\nSelect option [1]: ").strip() or "1"
    if choice.lower() == "m":
        manual = input("Enter folder path (e.g. /Volumes/MyDisk or ~/Downloads): ").strip()
        target = resolve_user_path(manual)
    elif choice.isdigit() and 1 <= int(choice) <= len(options):
        target = options[int(choice) - 1][1]
    else:
        print("Invalid selection.", file=sys.stderr)
        sys.exit(1)

if not target.is_dir():
    print(f"Error: folder not found: {target}", file=sys.stderr)
    sys.exit(1)

if target == script_dir:
    print(f"Error: cannot clean the ai-cleaner repo itself ({script_dir}). Pass a target folder, e.g.: ./start.sh ~", file=sys.stderr)
    sys.exit(1)

cfg = {
    "target_dir": str(target),
    "projects_dir": str(target / "Projects"),
    "to_sort_dir": str(target / "_TO_SORT"),
    "quarantine_dir": str(target / "_REVIEW_TRASH"),
    "min_duplicate_size_mb": 1,
}
config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(str(target))
PY
)"

cd "$SCRIPT_DIR"

SETTINGS_JSON="$(python3 - "$TARGET_DIR" <<'PY'
import json
import os
import sys

home = os.path.realpath(os.path.expanduser("~"))
deny = [
    f"read_file({home}/Library/Keychains/*)",
    f"read_file({home}/Library/Mail/*)",
    f"read_file({home}/Library/Messages/*)",
    f"read_file({home}/Library/Safari/*)",
    f"read_file({home}/Library/Cookies/*)",
    f"read_file({home}/Library/Preferences/*)",
    f"read_file({home}/Library/Accounts/*)",
    f"read_file({home}/.ssh/*)",
    f"read_file({home}/.gnupg/*)",
    f"read_file({home}/.aws/*)",
    f"read_file({home}/.Trash/*)",
]
print(json.dumps({"permissions": {"deny": deny}}, ensure_ascii=False))
PY
)"

SCAN_FLAGS="--fast-dupes"
if [[ "$TARGET_DIR" == /tmp/* || "$TARGET_DIR" == /private/tmp/* ]]; then
  SCAN_FLAGS="--min-dupe-mb 0.1 --min-cache-mb 0.1 --fast-dupes"
fi

INITIAL_PROMPT="Start auto-organizing the target folder (${TARGET_DIR}) for Wave 1 with minimal questions:
1. Run python3 scan.py ${SCAN_FLAGS} and read inventory_summary.md and inventory.json.
2. If helpful, inspect key unclear files with inspect_files.py.
3. Build migration_plan.json across the 3 folders (Projects/, _TO_SORT/, _REVIEW_TRASH/) and validate with python3 apply_plan.py --dry-run.
4. Reply strictly using the 10-line template from GEMINI.md (no full file listings or extra prose): only the 3-folder summary and confirmation prompt."

echo "============================================================"
echo " AI-Cleaner (single directory, managed inside agy)"
echo " Target folder: $TARGET_DIR"
echo " • Deletions (rm) are blocked; uncertain items -> _TO_SORT/"
echo " • File moves run only after your confirmation"
echo "============================================================"
echo ""

if [[ "$AUTO_START" -eq 1 ]]; then
  exec agy --sandbox --add-dir "$TARGET_DIR" --settings "$SETTINGS_JSON" -i "$INITIAL_PROMPT"
else
  exec agy --sandbox --add-dir "$TARGET_DIR" --settings "$SETTINGS_JSON"
fi
