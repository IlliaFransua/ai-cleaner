#!/usr/bin/env python3
"""Safe, non-destructive migration executor for AI-Cleaner (macOS).

Reads migration_plan.json, validates paths and collisions, runs in --dry-run
mode by default, verifies SHA-256 on cross-volume copies to external HDD
(moving originals to _VERIFIED_ON_HDD/ instead of deleting), logs every step
to executed_log.jsonl, and auto-generates rollback.py.

This script NEVER deletes files or directories.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
VALID_ACTIONS = {"move", "archive_to_hdd", "quarantine_trash", "to_sort"}

CACHE_SUBDIR_RE = re.compile(
    r"(?:cache|caches|gpucache|code\s*cache|shader\s*cache|disk\s*cache|"
    r"auto[\s-]*save|media\s*cache|peak\s*files|cacheclip|preview\s*files|"
    r"deriveddata|tmp|temp|logs|crash\s*reports)",
    re.IGNORECASE,
)

PROTECTED_EXACT_SUBPATHS = (
    "/System",
    "/Applications",
    "/Library/Keychains",
    "/private/var/db",
)

PROTECTED_HOME_REL = (
    "Library",
    ".ssh",
    ".gnupg",
    ".aws",
    ".Trash",
)

PROTECTED_PATH_SEGMENTS = {
    "Backups.backupdb",
    ".MobileBackups",
    ".timemachine",
}


def fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num} B"


def norm_path(raw: str) -> Path:
    return Path(os.path.abspath(os.path.expanduser(raw)))


def is_subpath(target: Path, root: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def is_safe_library_cache_src(resolved: Path, home: Path) -> bool:
    """Allow quarantining only explicit cache/log folders inside ~/Library (never Keychains/Mail/Prefs)."""
    lib = home / "Library"
    if not is_subpath(resolved, lib) or resolved == lib:
        return False
    rel = resolved.relative_to(lib).parts
    if len(rel) >= 2 and rel[0] in {"Caches", "Logs"}:
        return True
    if len(rel) >= 3 and rel[0] == "Developer" and (
        CACHE_SUBDIR_RE.search(rel[2]) or rel[2] in {"DerivedData", "Caches"}
    ):
        return True
    if len(rel) >= 3 and rel[0] == "Application Support" and CACHE_SUBDIR_RE.search(rel[-1]):
        return True
    return False


def check_protected(path: Path, allow_library_cache: bool = False) -> str | None:
    resolved = Path(os.path.realpath(path)) if path.exists() else path
    s = str(resolved)
    home = Path(os.path.realpath(os.path.expanduser("~")))

    for prefix in PROTECTED_EXACT_SUBPATHS:
        if s == prefix or s.startswith(prefix + "/"):
            return f"Protected macOS system path: {path}"

    for rel in PROTECTED_HOME_REL:
        protected_root = home / rel
        if is_subpath(resolved, protected_root):
            if rel == "Library" and allow_library_cache and is_safe_library_cache_src(resolved, home):
                continue
            return f"Protected home directory (~/{rel}): {path}"

    if any(seg in PROTECTED_PATH_SEGMENTS for seg in resolved.parts):
        return f"Protected Time Machine path: {path}"

    self_root = Path(os.path.realpath(SCRIPT_DIR))
    if is_subpath(resolved, self_root):
        return f"Cannot modify ai-cleaner workspace itself: {path}"

    return None


def measure_path(path: Path) -> tuple[int, int]:
    """Return (total_bytes, file_count) for a file or directory."""
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size, 1
        except OSError:
            return 0, 1
    total = 0
    count = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for fname in files:
            fpath = os.path.join(root, fname)
            try:
                total += os.lstat(fpath).st_size
                count += 1
            except OSError:
                continue
    return total, count


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def nearest_existing_parent(path: Path) -> Path:
    cur = path
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return cur


def same_filesystem(src: Path, dst: Path) -> bool:
    src_dev = os.lstat(src).st_dev
    dst_parent = nearest_existing_parent(dst.parent)
    dst_dev = os.lstat(dst_parent).st_dev
    return src_dev == dst_dev


def unique_path(path: Path) -> Path:
    if not path.exists() and not path.is_symlink():
        return path
    stem = path.stem if path.suffix else path.name
    suffix = path.suffix if path.suffix else ""
    idx = 2
    while True:
        candidate = path.with_name(f"{stem}__{idx}{suffix}")
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        idx += 1


def copy_and_verify(src: Path, dst: Path) -> tuple[int, int]:
    """Copy file or directory tree from src to dst and verify SHA-256 of every file."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    verified_files = 0
    verified_bytes = 0

    if src.is_symlink():
        link_target = os.readlink(src)
        os.symlink(link_target, dst)
        return 0, 0

    if src.is_file():
        shutil.copy2(src, dst)
        src_hash = sha256_file(src)
        dst_hash = sha256_file(dst)
        if src_hash != dst_hash:
            raise RuntimeError(f"SHA-256 mismatch for {src} -> {dst}")
        return 1, src.stat().st_size

    if src.is_dir():
        shutil.copytree(src, dst, symlinks=True, copy_function=shutil.copy2)
        for root, _dirs, files in os.walk(src, followlinks=False):
            rel_root = Path(root).relative_to(src)
            for fname in files:
                sfile = Path(root) / fname
                dfile = dst / rel_root / fname
                if sfile.is_symlink():
                    if not dfile.is_symlink():
                        raise RuntimeError(f"Symlink missing after copy: {dfile}")
                    continue
                if not dfile.is_file():
                    raise RuntimeError(f"File missing after copy: {dfile}")
                if sha256_file(sfile) != sha256_file(dfile):
                    raise RuntimeError(f"SHA-256 mismatch: {sfile} != {dfile}")
                verified_files += 1
                verified_bytes += sfile.stat().st_size
        return verified_files, verified_bytes

    raise RuntimeError(f"Unsupported file type: {src}")


def load_verified_dir(config_path: Path) -> Path:
    if config_path.is_file():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            raw = cfg.get("verified_moved_dir_home")
            if raw:
                return norm_path(raw)
        except Exception:
            pass
    return norm_path("~/_VERIFIED_ON_HDD")


def build_verified_backup_dst(src: Path, verified_root: Path) -> Path:
    home = Path(os.path.realpath(os.path.expanduser("~")))
    try:
        rel = Path(os.path.realpath(src)).relative_to(home)
    except ValueError:
        rel = Path(src.name)
    return unique_path(verified_root / rel)


def write_rollback_script(rollback_path: Path, log_path: Path) -> None:
    script = f'''#!/usr/bin/env python3
"""Auto-generated non-destructive rollback script for AI-Cleaner.

Defaults to --dry-run. Run with --execute to restore moved items in reverse order.
Copies made on external HDD are NEVER deleted by rollback.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

LOG_PATH = Path({str(log_path)!r})


def main() -> None:
    parser = argparse.ArgumentParser(description="Rollback AI-Cleaner operations.")
    parser.add_argument("--execute", action="store_true", help="Actually restore files (default is dry-run)")
    args = parser.parse_args()

    if not LOG_PATH.is_file():
        print(f"Log not found: {{LOG_PATH}}", file=sys.stderr)
        sys.exit(1)

    records = [
        json.loads(line)
        for line in LOG_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    records.reverse()

    mode = "EXECUTE" if args.execute else "DRY-RUN"
    print(f"=== AI-Cleaner Rollback ({{mode}}) — {{len(records)}} operations ===")

    errors = 0
    for idx, rec in enumerate(records, 1):
        restore_from = Path(rec["rollback_from"])
        restore_to = Path(rec["rollback_to"])
        print(f"[{{idx}}] {{restore_from}} -> {{restore_to}}")

        if not restore_from.exists() and not restore_from.is_symlink():
            print(f"  SKIP: source missing: {{restore_from}}")
            errors += 1
            continue
        if restore_to.exists() or restore_to.is_symlink():
            print(f"  SKIP: target already exists (refusing to overwrite): {{restore_to}}")
            errors += 1
            continue

        if args.execute:
            restore_to.parent.mkdir(parents=True, exist_ok=True)
            os.rename(restore_from, restore_to)

    if not args.execute:
        print("\\nDry-run complete. To restore, run: python3 rollback.py --execute")
    elif errors:
        print(f"\\nRollback completed with {{errors}} skipped item(s).", file=sys.stderr)
        sys.exit(1)
    else:
        print("\\nRollback completed cleanly.")


if __name__ == "__main__":
    main()
'''
    rollback_path.write_text(script, encoding="utf-8")
    try:
        os.chmod(rollback_path, 0o755)
    except OSError:
        pass


def validate_plan(
    operations: list[dict[str, Any]],
    allow_low_confidence: bool,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Validate all operations and return (prepared_ops, errors, warnings)."""
    prepared: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    seen_srcs: list[Path] = []
    seen_dsts: set[Path] = set()

    for idx, raw in enumerate(operations, 1):
        action = str(raw.get("action") or "").strip()
        if action not in VALID_ACTIONS:
            errors.append(f"Op #{idx}: invalid action '{action}' (expected one of {sorted(VALID_ACTIONS)})")
            continue

        src_raw = raw.get("src")
        dst_raw = raw.get("dst")
        if not src_raw or not dst_raw:
            errors.append(f"Op #{idx}: both 'src' and 'dst' are required.")
            continue

        src = norm_path(str(src_raw))
        dst = norm_path(str(dst_raw))
        confidence = float(raw.get("confidence", 1.0))
        reason = str(raw.get("reason") or "")

        src_err = check_protected(src, allow_library_cache=(action == "quarantine_trash"))
        if src_err:
            errors.append(f"Op #{idx}: {src_err}")
        dst_err = check_protected(dst, allow_library_cache=False)
        if dst_err:
            errors.append(f"Op #{idx}: {dst_err}")

        if src == dst:
            errors.append(f"Op #{idx}: src and dst are identical: {src}")
            continue

        if not src.exists() and not src.is_symlink():
            errors.append(f"Op #{idx}: src does not exist: {src}")
            continue

        for prev_src in seen_srcs:
            if prev_src == src or is_subpath(src, prev_src) or is_subpath(prev_src, src):
                errors.append(f"Op #{idx}: overlapping src paths in plan: {src} vs {prev_src}")
                break
        seen_srcs.append(src)

        if dst.exists() or dst.is_symlink():
            errors.append(f"Op #{idx}: dst already exists (refusing overwrite): {dst}")
            continue

        if is_subpath(dst, src):
            errors.append(f"Op #{idx}: cannot move directory into itself: {src} -> {dst}")
            continue

        if dst in seen_dsts:
            errors.append(f"Op #{idx}: duplicate dst in plan: {dst}")
            continue

        if confidence < 0.8:
            if action == "to_sort":
                # Uncertain items intentionally routed to _TO_SORT/ for fast visual review in Finder
                warnings.append(f"Op #{idx}: routed to _TO_SORT/ (conf={confidence:.2f}): {src} -> {dst}")
            else:
                msg = f"Op #{idx}: low confidence ({confidence:.2f}) for {src} -> {dst}"
                if allow_low_confidence:
                    warnings.append(msg)
                else:
                    errors.append(
                        msg
                        + " (route uncertain items with action='to_sort' into _TO_SORT/ instead of trash/projects)"
                    )

        size_bytes, file_count = measure_path(src)
        same_fs = same_filesystem(src, dst)
        effective_mode = "atomic_rename"
        if action == "archive_to_hdd" or not same_fs:
            effective_mode = "copy_verify_and_quarantine_src"

        seen_dsts.add(dst)
        prepared.append(
            {
                "index": idx,
                "action": action,
                "effective_mode": effective_mode,
                "src": src,
                "dst": dst,
                "size_bytes": size_bytes,
                "file_count": file_count,
                "confidence": confidence,
                "reason": reason,
            }
        )

    return prepared, errors, warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe non-destructive migration executor (dry-run by default).")
    parser.add_argument("--plan", default=str(SCRIPT_DIR / "migration_plan.json"), help="Path to migration_plan.json")
    parser.add_argument("--config", default=str(SCRIPT_DIR / "config.json"), help="Path to config.json")
    parser.add_argument("--log", default=str(SCRIPT_DIR / "executed_log.jsonl"), help="Execution log path")
    parser.add_argument("--rollback", default=str(SCRIPT_DIR / "rollback.py"), help="Generated rollback script path")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files (default)")
    parser.add_argument("--execute", action="store_true", help="Execute validated plan")
    parser.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt with --execute")
    parser.add_argument("--allow-low-confidence", action="store_true", help="Allow ops with confidence < 0.8")
    args = parser.parse_args()

    execute = bool(args.execute) and not bool(args.dry_run)
    plan_path = Path(args.plan)
    if not plan_path.is_file():
        print(f"Error: plan file not found: {plan_path}", file=sys.stderr)
        sys.exit(1)

    plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
    operations = plan_data.get("operations")
    if not isinstance(operations, list):
        print("Error: migration_plan.json must contain an 'operations' array.", file=sys.stderr)
        sys.exit(1)

    prepared, errors, warnings = validate_plan(operations, allow_low_confidence=args.allow_low_confidence)
    verified_root = load_verified_dir(Path(args.config))

    total_bytes = sum(op["size_bytes"] for op in prepared)
    total_files = sum(op["file_count"] for op in prepared)
    mode_label = "EXECUTE" if execute else "DRY-RUN"

    print(f"=== AI-Cleaner Migration Plan ({mode_label}) ===")
    print(f"Operations: {len(prepared)} | Files: {total_files} | Total size: {fmt_bytes(total_bytes)}")
    print()

    for op in prepared:
        tag = "SHA-256 COPY -> _VERIFIED_ON_HDD" if op["effective_mode"] != "atomic_rename" else "ATOMIC MOVE"
        print(
            f"[{op['index']}] ({op['action']} / {tag}) "
            f"{fmt_bytes(op['size_bytes'])} | conf={op['confidence']:.2f}\n"
            f"    SRC: {op['src']}\n"
            f"    DST: {op['dst']}"
        )
        if op["reason"]:
            print(f"    WHY: {op['reason']}")

    if warnings:
        print("\nWarnings:")
        for w in warnings:
            print(f"  - {w}")

    if errors:
        print("\nValidation FAILED (fix these before executing):", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)

    if not execute:
        print("\nDry-run passed with 0 errors. No files were modified.")
        print("To apply in Terminal, run:")
        print(f"  python3 {Path(__file__).name} --plan {plan_path} --execute")
        return

    if not args.yes:
        print(f"\nAbout to apply {len(prepared)} operation(s) ({fmt_bytes(total_bytes)}).")
        print(f"Cross-volume originals will be moved after SHA-256 check to: {verified_root}")
        confirm = input("Type YES to proceed: ").strip()
        if confirm != "YES":
            print("Aborted by user. No files were modified.")
            sys.exit(0)

    log_path = Path(args.log)
    rollback_path = Path(args.rollback)
    write_rollback_script(rollback_path, log_path)

    completed = 0
    with open(log_path, "a", encoding="utf-8") as log_f:
        for op in prepared:
            src: Path = op["src"]
            dst: Path = op["dst"]
            try:
                if op["effective_mode"] == "atomic_rename":
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(src, dst)
                    record = {
                        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "action": op["action"],
                        "mode": "atomic_rename",
                        "src": str(src),
                        "dst": str(dst),
                        "rollback_from": str(dst),
                        "rollback_to": str(src),
                    }
                else:
                    v_files, v_bytes = copy_and_verify(src, dst)
                    backup_dst = build_verified_backup_dst(src, verified_root)
                    backup_dst.parent.mkdir(parents=True, exist_ok=True)
                    os.rename(src, backup_dst)
                    record = {
                        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "action": op["action"],
                        "mode": "copy_verify_and_quarantine_src",
                        "src": str(src),
                        "dst": str(dst),
                        "verified_files": v_files,
                        "verified_bytes": v_bytes,
                        "verified_local_backup": str(backup_dst),
                        "rollback_from": str(backup_dst),
                        "rollback_to": str(src),
                    }
                log_f.write(json.dumps(record, ensure_ascii=False) + "\n")
                log_f.flush()
                completed += 1
                print(f"OK [{op['index']}/{len(prepared)}]: {src.name} -> {dst}")
            except Exception as exc:
                print(f"ERROR on Op #{op['index']} ({src}): {exc}", file=sys.stderr)
                print(f"Stopped safely after {completed} operation(s). Rollback available: python3 {rollback_path.name}", file=sys.stderr)
                sys.exit(1)

    print(f"\nDone! Completed {completed}/{len(prepared)} operations.")
    print(f"Log:      {log_path}")
    print(f"Rollback: python3 {rollback_path.name} --dry-run")


if __name__ == "__main__":
    main()
