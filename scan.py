#!/usr/bin/env python3
"""Read-Only filesystem scanner for AI-Cleaner (macOS / FH Web Design).

Indexes ~/ and an optional external volume into compact inventory.json and
inventory_summary.md without modifying any user files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent

# Never traverse these directories when scanning ~/
HOME_TOP_EXCLUDES = {
    "Library",
    ".Trash",
    ".ssh",
    ".gnupg",
    ".aws",
    ".config",
    ".cache",
    ".npm",
    ".pnpm-store",
    ".yarn",
    ".cargo",
    ".rustup",
    ".pyenv",
    ".nvm",
    ".rbenv",
    ".conda",
    ".ollama",
    ".docker",
    ".gemini",
    ".claude",
    ".vscode",
    ".cursor",
    ".local",
    ".oh-my-zsh",
    ".zcompdump",
    "Applications",
}

# Never traverse these directories anywhere
GLOBAL_DIR_EXCLUDES = {
    ".Spotlight-V100",
    ".fseventsd",
    ".Trashes",
    ".TemporaryItems",
    ".DocumentRevisions-V100",
    "Backups.backupdb",
    ".MobileBackups",
    ".timemachine",
    "$RECYCLE.BIN",
    "System Volume Information",
    "__pycache__",
    "_REVIEW_TRASH",
    "_TO_SORT",
    "_VERIFIED_ON_HDD",
}

# Directories that must never themselves be classified as a single atomic project
NON_PROJECT_CONTAINERS = {
    "Desktop",
    "Documents",
    "Downloads",
    "Pictures",
    "Movies",
    "Music",
    "Public",
    "Projects",
    "Work",
    "FH",
    "Uni",
    "Studium",
    "Archive",
    "Archiv",
    "Backup",
    "Backups",
}

MACOS_BUNDLE_SUFFIXES = (
    ".app",
    ".photoslibrary",
    ".fcpbundle",
    ".key",
    ".pages",
    ".numbers",
    ".sketch",
    ".logicx",
    ".band",
    ".imovielibrary",
    ".pxd",
    ".xcodeproj",
    ".xcworkspace",
    ".bundle",
    ".framework",
    ".plugin",
    ".theater",
    ".tvlibrary",
    ".musiclibrary",
)

WEB_PROJECT_FILES = {
    "package.json",
    "index.html",
    "composer.json",
    "vite.config.js",
    "vite.config.ts",
    "vite.config.mjs",
    "next.config.js",
    "next.config.mjs",
    "next.config.ts",
    "nuxt.config.ts",
    "nuxt.config.js",
    "astro.config.mjs",
    "astro.config.ts",
    "svelte.config.js",
    "cargo.toml",
    "pyproject.toml",
}

WEB_PROJECT_DIRS = {".git", "wp-content"}

DESIGN_PACKAGE_EXTS = {".indd", ".prproj", ".aep", ".c4d", ".blend", ".drp"}
DESIGN_SOURCE_EXTS = {".ai", ".psd", ".xd", ".fig", ".afdesign", ".afphoto"}
DESIGN_ASSET_DIRS = {"links", "document fonts", "img", "images", "assets", "fonts", "footage", "media"}

INSTALLER_EXTS = {".dmg", ".pkg", ".iso", ".msi", ".exe"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tgz", ".gz", ".tar"}
REGENERABLE_CACHE_DIRS = {
    "node_modules",
    ".next",
    ".nuxt",
    ".vite",
    ".parcel-cache",
    ".turbo",
    ".svelte-kit",
    ".astro",
    "DerivedData",
    "Adobe Premiere Pro Auto-Save",
    "Adobe After Effects Auto-Save",
    "After Effects Disk Cache",
    "Media Cache",
    "Media Cache Files",
    "Peak Files",
    "CacheClip",
}

# Sensitive dot-directories in ~/ that must NEVER be scanned even for cache sizes
SENSITIVE_DOT_DIRS = {
    ".Trash",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".config",
    ".local",
    ".gemini",
    ".claude",
    ".vscode",
    ".cursor",
    ".oh-my-zsh",
    ".Spotlight-V100",
    ".fseventsd",
}

# Folder-name patterns inside ~/Library/Application Support/<App>/ that indicate regenerable caches
APP_SUPPORT_CACHE_NAME_RE = re.compile(
    r"(?:cache|caches|gpucache|code\s*cache|shader\s*cache|disk\s*cache|"
    r"auto[\s-]*save|media\s*cache|peak\s*files|cacheclip|preview\s*files|"
    r"deriveddata|tmp|temp|logs|crash\s*reports)",
    re.IGNORECASE,
)

FH_HINT_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"(?:ws|ss)[_\s-]?\d{2}(?:[_\s-]?\d{2})?|"
    r"sem(?:ester)?[_\s-]?\d+|"
    r"fh|hochschule|studium|bachelor[a-z]*|thesis|praxissemester|modul[a-z]*|abgabe|klausur|"
    r"typo[a-z]*|webdesign|screendesign|interfacedesign|gestaltung|fotografie|bewegtbild|"
    r"portfolio|ux|ui"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num} B"


def iso_date(ts: float | None) -> str | None:
    if ts is None or ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def find_fh_hints(text: str) -> list[str]:
    matches = {m.group(0).lower() for m in FH_HINT_RE.finditer(text)}
    return sorted(matches)[:8]


def is_macos_bundle(name: str) -> bool:
    low = name.lower()
    return any(low.endswith(sfx) for sfx in MACOS_BUNDLE_SUFFIXES)


def detect_atomic_project(
    dir_path: Path,
    dir_names: list[str],
    file_names: list[str],
    depth_from_root: int,
) -> tuple[str, list[str]] | None:
    """Return (project_type, markers) if dir_path is an atomic project/bundle."""
    if depth_from_root == 0:
        return None
    if depth_from_root == 1 and dir_path.name in NON_PROJECT_CONTAINERS:
        return None

    if is_macos_bundle(dir_path.name):
        return ("macos_bundle", [Path(dir_path.name).suffix.lower()])

    lower_dirs = {d.lower() for d in dir_names}
    lower_files = {f.lower() for f in file_names}
    file_exts = {Path(f).suffix.lower() for f in file_names}

    web_markers: list[str] = []
    for d in WEB_PROJECT_DIRS:
        if d in lower_dirs:
            web_markers.append(d)
    for f in WEB_PROJECT_FILES:
        if f in lower_files:
            web_markers.append(f)
    if web_markers:
        return ("web_project", sorted(set(web_markers)))

    design_markers: list[str] = []
    for ext in DESIGN_PACKAGE_EXTS:
        if ext in file_exts:
            design_markers.append(ext)
    if "links" in lower_dirs and "document fonts" in lower_dirs:
        design_markers.append("Links+Document fonts")
    if design_markers:
        return ("design_package", sorted(set(design_markers)))

    if (file_exts & DESIGN_SOURCE_EXTS) and (lower_dirs & DESIGN_ASSET_DIRS):
        markers = sorted(file_exts & DESIGN_SOURCE_EXTS) + sorted(lower_dirs & DESIGN_ASSET_DIRS)
        return ("design_project", markers)

    return None


def measure_subtree(
    root_path: Path,
    permission_errors: list[str],
    record_regenerable: bool = True,
) -> dict[str, Any]:
    """Measure total bytes, file count, mtime range, extensions, and inner caches."""
    total_bytes = 0
    file_count = 0
    min_mtime: float | None = None
    max_mtime: float | None = None
    ext_counts: Counter[str] = Counter()
    caches: list[dict[str, Any]] = []

    stack = [root_path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name in GLOBAL_DIR_EXCLUDES:
                                continue
                            if record_regenerable and entry.name in REGENERABLE_CACHE_DIRS:
                                c_stats = measure_subtree(
                                    Path(entry.path),
                                    permission_errors,
                                    record_regenerable=False,
                                )
                                total_bytes += c_stats["size_bytes"]
                                file_count += c_stats["file_count"]
                                caches.append(
                                    {
                                        "path": entry.path,
                                        "name": entry.name,
                                        "size_bytes": c_stats["size_bytes"],
                                        "file_count": c_stats["file_count"],
                                    }
                                )
                            else:
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            total_bytes += st.st_size
                            file_count += 1
                            mt = st.st_mtime
                            min_mtime = mt if min_mtime is None else min(min_mtime, mt)
                            max_mtime = mt if max_mtime is None else max(max_mtime, mt)
                            ext = Path(entry.name).suffix.lower() or "<no_ext>"
                            ext_counts[ext] += 1
                    except PermissionError:
                        permission_errors.append(entry.path)
                    except OSError:
                        continue
        except PermissionError:
            permission_errors.append(str(current))
        except OSError:
            continue

    return {
        "size_bytes": total_bytes,
        "file_count": file_count,
        "min_date": iso_date(min_mtime),
        "max_date": iso_date(max_mtime),
        "top_extensions": dict(ext_counts.most_common(6)),
        "regenerable_caches": caches,
    }


def sampled_hash(path: str, chunk: int = 65536) -> str | None:
    """Fast 3-point SHA-256 (head + middle + tail) for large files on slow USB HDDs."""
    try:
        size = os.path.getsize(path)
        h = hashlib.sha256()
        h.update(str(size).encode("ascii"))
        with open(path, "rb") as f:
            h.update(f.read(chunk))
            if size > chunk * 3:
                f.seek(size // 2 - chunk // 2)
                h.update(f.read(chunk))
            if size > chunk * 2:
                f.seek(max(0, size - chunk))
                h.update(f.read(chunk))
        return h.hexdigest()
    except OSError:
        return None


def full_hash(path: str, chunk: int = 1024 * 1024) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                data = f.read(chunk)
                if not data:
                    break
                h.update(data)
        return h.hexdigest()
    except OSError:
        return None


def find_duplicates(
    candidates: list[dict[str, Any]],
    max_groups: int = 200,
    fast_dupes: bool = False,
    full_hash_limit_bytes: int = 256 * 1024 * 1024,
    show_progress: bool = True,
) -> dict[str, Any]:
    by_size: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in candidates:
        by_size[item["size_bytes"]].append(item)

    collision_items = [item for items in by_size.values() if len(items) >= 2 for item in items]
    if show_progress and collision_items:
        print(
            f"[scan] Checking {len(collision_items)} same-size files for duplicates...",
            file=sys.stderr,
            flush=True,
        )

    by_partial: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for idx, item in enumerate(collision_items, 1):
        ph = sampled_hash(item["path"])
        if ph:
            by_partial[(item["size_bytes"], ph)].append(item)
        if show_progress and idx % 500 == 0:
            print(f"[scan] Sampled {idx}/{len(collision_items)} candidates...", file=sys.stderr, flush=True)

    by_final: dict[tuple[int, str, str], list[dict[str, Any]]] = defaultdict(list)
    for (size, ph), items in by_partial.items():
        if len(items) < 2:
            continue
        use_sampled_only = fast_dupes or (full_hash_limit_bytes > 0 and size > full_hash_limit_bytes)
        if use_sampled_only:
            by_final[(size, ph, "sampled_3pt")].extend(items)
        else:
            for item in items:
                fh = full_hash(item["path"])
                if fh:
                    by_final[(size, fh, "full_sha256")].append(item)

    groups: list[dict[str, Any]] = []
    total_wasted = 0
    cross_volume_count = 0

    for (size, digest, match_type), items in by_final.items():
        if len(items) < 2:
            continue
        wasted = size * (len(items) - 1)
        total_wasted += wasted
        roots_present = sorted({i["root_label"] for i in items})
        is_cross = len(roots_present) > 1
        if is_cross:
            cross_volume_count += 1
        groups.append(
            {
                "sha256": digest,
                "match_type": match_type,
                "size_bytes": size,
                "wasted_bytes": wasted,
                "count": len(items),
                "cross_volume": is_cross,
                "roots": roots_present,
                "paths": [i["path"] for i in items],
            }
        )

    groups.sort(key=lambda g: (g["cross_volume"], g["wasted_bytes"]), reverse=True)
    return {
        "total_groups": len(groups),
        "cross_volume_groups": cross_volume_count,
        "total_wasted_bytes": total_wasted,
        "top_groups": groups[:max_groups],
    }


def scan_root(
    root_path: Path,
    root_label: str,
    is_home: bool,
    max_tree_depth: int,
    min_dupe_bytes: int,
    self_dir: Path,
    show_progress: bool = True,
) -> dict[str, Any]:
    atomic_projects: list[dict[str, Any]] = []
    clutter_caches: list[dict[str, Any]] = []
    installers: list[dict[str, Any]] = []
    archives: list[dict[str, Any]] = []
    loose_folders: list[dict[str, Any]] = []
    dupe_candidates: list[dict[str, Any]] = []
    permission_errors: list[str] = []
    dir_agg: dict[str, dict[str, Any]] = {}
    last_progress_ts = time.monotonic()
    visited_dirs = 0

    def maybe_report_progress() -> None:
        nonlocal last_progress_ts
        if not show_progress:
            return
        now = time.monotonic()
        if now - last_progress_ts >= 2.0:
            totals = dir_agg.get(str(root_path), {"size_bytes": 0, "file_count": 0})
            print(
                f"[scan] {root_label}: {visited_dirs} dirs, "
                f"{totals['file_count']} files, {fmt_bytes(totals['size_bytes'])}...",
                file=sys.stderr,
                flush=True,
            )
            last_progress_ts = now

    def ensure_agg(path_str: str, depth: int) -> dict[str, Any]:
        node = dir_agg.get(path_str)
        if node is None:
            node = {
                "path": path_str,
                "depth": depth,
                "size_bytes": 0,
                "file_count": 0,
                "min_mtime": None,
                "max_mtime": None,
                "exts": Counter(),
                "fh_hints": find_fh_hints(Path(path_str).name),
            }
            dir_agg[path_str] = node
        return node

    def bubble_up(dir_path: Path, size_bytes: int, file_count: int, min_mt: float | None, max_mt: float | None, ext_map: dict[str, int] | None = None) -> None:
        rel_parts = dir_path.relative_to(root_path).parts
        for d in range(0, min(len(rel_parts), max_tree_depth) + 1):
            ancestor = root_path.joinpath(*rel_parts[:d]) if d > 0 else root_path
            agg = ensure_agg(str(ancestor), d)
            agg["size_bytes"] += size_bytes
            agg["file_count"] += file_count
            if min_mt is not None:
                agg["min_mtime"] = min_mt if agg["min_mtime"] is None else min(agg["min_mtime"], min_mt)
            if max_mt is not None:
                agg["max_mtime"] = max_mt if agg["max_mtime"] is None else max(agg["max_mtime"], max_mt)
            if ext_map:
                agg["exts"].update(ext_map)

    ensure_agg(str(root_path), 0)

    stack: list[tuple[Path, int]] = [(root_path, 0)]
    while stack:
        current, depth = stack.pop()
        visited_dirs += 1
        maybe_report_progress()
        try:
            entries = list(os.scandir(current))
        except PermissionError:
            permission_errors.append(str(current))
            continue
        except OSError:
            continue

        dir_entries: list[os.DirEntry[str]] = []
        file_entries: list[os.DirEntry[str]] = []
        for entry in entries:
            if entry.is_symlink():
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name in GLOBAL_DIR_EXCLUDES:
                        continue
                    if depth == 0 and (entry.name in HOME_TOP_EXCLUDES or (is_home and entry.name.startswith(".")) or entry.name.startswith(".")):
                        continue
                    if Path(os.path.realpath(entry.path)) == self_dir:
                        continue
                    dir_entries.append(entry)
                elif entry.is_file(follow_symlinks=False):
                    file_entries.append(entry)
            except PermissionError:
                permission_errors.append(entry.path)
            except OSError:
                continue

        dir_names = [e.name for e in dir_entries]
        file_names = [e.name for e in file_entries]

        detected = detect_atomic_project(current, dir_names, file_names, depth)
        if detected is not None:
            proj_type, markers = detected
            stats = measure_subtree(current, permission_errors, record_regenerable=True)
            hints = find_fh_hints(str(current.relative_to(root_path)))
            atomic_projects.append(
                {
                    "path": str(current),
                    "root_label": root_label,
                    "type": proj_type,
                    "markers": markers,
                    "size_bytes": stats["size_bytes"],
                    "file_count": stats["file_count"],
                    "min_date": stats["min_date"],
                    "max_date": stats["max_date"],
                    "top_extensions": stats["top_extensions"],
                    "fh_hints": hints,
                    "regenerable_caches": stats["regenerable_caches"],
                }
            )
            for c in stats["regenerable_caches"]:
                clutter_caches.append(
                    {
                        **c,
                        "parent_project": str(current),
                        "parent_last_modified": stats["max_date"],
                        "root_label": root_label,
                    }
                )
            bubble_up(
                current,
                stats["size_bytes"],
                stats["file_count"],
                None,
                None,
                stats["top_extensions"],
            )
            continue

        # Not an atomic project: process direct loose files and enqueue child dirs
        dir_names_lower = {d.lower() for d in dir_names}
        loose_size = 0
        loose_count = 0
        loose_min_mt: float | None = None
        loose_max_mt: float | None = None
        loose_exts: Counter[str] = Counter()
        sample_files: list[str] = []

        for fe in file_entries:
            try:
                st = fe.stat(follow_symlinks=False)
            except PermissionError:
                permission_errors.append(fe.path)
                continue
            except OSError:
                continue

            if fe.name == ".DS_Store":
                continue

            size = st.st_size
            mt = st.st_mtime
            ext = Path(fe.name).suffix.lower() or "<no_ext>"

            loose_size += size
            loose_count += 1
            loose_min_mt = mt if loose_min_mt is None else min(loose_min_mt, mt)
            loose_max_mt = mt if loose_max_mt is None else max(loose_max_mt, mt)
            loose_exts[ext] += 1
            if len(sample_files) < 8:
                sample_files.append(fe.name)

            if ext in INSTALLER_EXTS:
                installers.append(
                    {
                        "path": fe.path,
                        "size_bytes": size,
                        "mtime": iso_date(mt),
                        "root_label": root_label,
                    }
                )
            elif ext in ARCHIVE_EXTS:
                stem = Path(fe.name).stem
                if stem.lower().endswith(".tar"):
                    stem = stem[:-4]
                archives.append(
                    {
                        "path": fe.path,
                        "size_bytes": size,
                        "mtime": iso_date(mt),
                        "has_unpacked_sibling": stem.lower() in dir_names_lower,
                        "root_label": root_label,
                    }
                )

            if min_dupe_bytes > 0 and size >= min_dupe_bytes:
                dupe_candidates.append(
                    {
                        "path": fe.path,
                        "size_bytes": size,
                        "root_label": root_label,
                    }
                )

        if loose_count > 0:
            bubble_up(current, loose_size, loose_count, loose_min_mt, loose_max_mt, dict(loose_exts))
            loose_folders.append(
                {
                    "path": str(current),
                    "root_label": root_label,
                    "direct_files": loose_count,
                    "direct_size_bytes": loose_size,
                    "min_date": iso_date(loose_min_mt),
                    "max_date": iso_date(loose_max_mt),
                    "top_extensions": dict(loose_exts.most_common(6)),
                    "sample_files": sample_files,
                    "fh_hints": find_fh_hints(str(current.relative_to(root_path)) + " " + " ".join(sample_files)),
                }
            )

        for de in dir_entries:
            child_path = Path(de.path)
            if de.name in REGENERABLE_CACHE_DIRS:
                c_stats = measure_subtree(child_path, permission_errors, record_regenerable=False)
                clutter_caches.append(
                    {
                        "path": de.path,
                        "name": de.name,
                        "size_bytes": c_stats["size_bytes"],
                        "file_count": c_stats["file_count"],
                        "parent_project": str(current),
                        "parent_last_modified": c_stats["max_date"],
                        "root_label": root_label,
                    }
                )
                bubble_up(child_path, c_stats["size_bytes"], c_stats["file_count"], None, None)
                continue
            if is_macos_bundle(de.name):
                b_stats = measure_subtree(child_path, permission_errors, record_regenerable=False)
                atomic_projects.append(
                    {
                        "path": de.path,
                        "root_label": root_label,
                        "type": "macos_bundle",
                        "markers": [Path(de.name).suffix.lower()],
                        "size_bytes": b_stats["size_bytes"],
                        "file_count": b_stats["file_count"],
                        "min_date": b_stats["min_date"],
                        "max_date": b_stats["max_date"],
                        "top_extensions": b_stats["top_extensions"],
                        "fh_hints": find_fh_hints(de.name),
                        "regenerable_caches": [],
                    }
                )
                bubble_up(child_path, b_stats["size_bytes"], b_stats["file_count"], None, None)
                continue
            stack.append((child_path, depth + 1))

    tree_nodes = []
    for node in dir_agg.values():
        if node["depth"] <= max_tree_depth and (node["file_count"] > 0 or node["depth"] <= 1):
            tree_nodes.append(
                {
                    "path": node["path"],
                    "depth": node["depth"],
                    "size_bytes": node["size_bytes"],
                    "file_count": node["file_count"],
                    "min_date": iso_date(node["min_mtime"]),
                    "max_date": iso_date(node["max_mtime"]),
                    "top_extensions": dict(node["exts"].most_common(5)),
                    "fh_hints": node["fh_hints"],
                }
            )
    tree_nodes.sort(key=lambda n: (n["depth"], -n["size_bytes"]))

    atomic_projects.sort(key=lambda p: p["size_bytes"], reverse=True)
    clutter_caches.sort(key=lambda c: c["size_bytes"], reverse=True)
    installers.sort(key=lambda i: i["size_bytes"], reverse=True)
    archives.sort(key=lambda a: (not a["has_unpacked_sibling"], -a["size_bytes"]))
    loose_folders.sort(key=lambda f: f["direct_size_bytes"], reverse=True)

    root_totals = dir_agg.get(str(root_path), {"size_bytes": 0, "file_count": 0})
    return {
        "label": root_label,
        "path": str(root_path),
        "total_size_bytes": root_totals["size_bytes"],
        "total_file_count": root_totals["file_count"],
        "tree": tree_nodes[:400],
        "atomic_projects": atomic_projects,
        "clutter": {
            "regenerable_caches": clutter_caches[:200],
            "installers": installers[:200],
            "archives": archives[:200],
        },
        "loose_folders": loose_folders[:300],
        "dupe_candidates": dupe_candidates,
        "permission_errors": sorted(set(permission_errors))[:100],
    }


def list_installed_apps(app_dirs: list[Path]) -> list[str]:
    """Read-Only listing of installed macOS .app bundle names (names only, no content reads)."""
    names: set[str] = set()
    for d in app_dirs:
        if not d.is_dir():
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    if entry.name.lower().endswith(".app"):
                        names.add(entry.name[:-4])
        except (PermissionError, OSError):
            continue
    return sorted(names, key=str.lower)


def match_app_installed(app_or_tool: str, category: str, installed_apps: list[str]) -> bool | None:
    """Best-effort check whether an app cache corresponds to an installed .app bundle."""
    if not installed_apps or category in {"dot_cache", "hidden_tool_dir"}:
        return None
    installed_norm = [re.sub(r"[^a-z0-9]+", "", a.lower()) for a in installed_apps]
    raw_tokens = [
        t for t in re.split(r"[^a-z0-9]+", app_or_tool.lower())
        if len(t) >= 3 and t not in {"com", "org", "net", "app", "mac", "macos", "desktop", "helper", "common", "cache", "caches", "files", "media", "peak", "logs", "deriveddata"}
    ]
    if not raw_tokens:
        return None
    for tok in raw_tokens:
        if any(tok in app_n for app_n in installed_norm):
            return True
    return False


def discover_system_and_tool_caches(
    home_path: Path,
    min_cache_bytes: int = 10 * 1024 * 1024,
    permission_errors: list[str] | None = None,
    installed_apps: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Read-Only discovery of unknown app/language caches in ~/ (stat-only, no file reads).

    Inspects:
      1. ~/Library/Caches/<App> (all depth-1 folders — Apple-defined cache root)
      2. ~/Library/Logs/<App> (depth-1 folders)
      3. ~/Library/Developer/* (e.g. Xcode/DerivedData, CoreSimulator/Caches)
      4. ~/Library/Application Support/<App>/* (ONLY subfolders whose name matches cache/temp patterns)
      5. ~/.cache/<tool> and non-sensitive top-level hidden tool dirs (e.g. ~/.npm, ~/.gradle, ~/.cargo)
    """
    errs = permission_errors if permission_errors is not None else []
    discovered: list[dict[str, Any]] = []

    def add_candidate(path: Path, category: str, app_hint: str) -> None:
        if not path.is_dir() or path.is_symlink():
            return
        stats = measure_subtree(path, errs, record_regenerable=False)
        if stats["size_bytes"] >= min_cache_bytes:
            discovered.append(
                {
                    "path": str(path),
                    "category": category,
                    "app_or_tool": app_hint,
                    "likely_installed": match_app_installed(app_hint, category, installed_apps or []),
                    "size_bytes": stats["size_bytes"],
                    "file_count": stats["file_count"],
                    "last_modified": stats["max_date"],
                }
            )

    def iter_subdirs(parent: Path) -> list[Path]:
        if not parent.is_dir() or parent.is_symlink():
            return []
        out: list[Path] = []
        try:
            with os.scandir(parent) as it:
                for entry in it:
                    if not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
                        out.append(Path(entry.path))
        except PermissionError:
            errs.append(str(parent))
        except OSError:
            pass
        return out

    # 1. ~/Library/Caches/<App>
    for child in iter_subdirs(home_path / "Library" / "Caches"):
        add_candidate(child, "macos_library_cache", child.name)

    # 2. ~/Library/Logs/<App>
    for child in iter_subdirs(home_path / "Library" / "Logs"):
        add_candidate(child, "macos_library_logs", child.name)

    # 3. ~/Library/Developer (depth 2, e.g. Xcode/DerivedData, CoreSimulator/Caches)
    dev_root = home_path / "Library" / "Developer"
    for tool_dir in iter_subdirs(dev_root):
        for sub in iter_subdirs(tool_dir):
            if APP_SUPPORT_CACHE_NAME_RE.search(sub.name) or sub.name in {"DerivedData", "Archives", "Caches"}:
                add_candidate(sub, "macos_developer_cache", f"{tool_dir.name}/{sub.name}")

    # 4. ~/Library/Application Support/<App>/*cache* (depth 2 and 3, strictly cache-named dirs only)
    app_sup = home_path / "Library" / "Application Support"
    for app_dir in iter_subdirs(app_sup):
        for sub in iter_subdirs(app_dir):
            if APP_SUPPORT_CACHE_NAME_RE.search(sub.name):
                add_candidate(sub, "app_support_cache", f"{app_dir.name}/{sub.name}")
            elif sub.name.lower() in {"common", "default", "profiles"}:
                for sub2 in iter_subdirs(sub):
                    if APP_SUPPORT_CACHE_NAME_RE.search(sub2.name):
                        add_candidate(sub2, "app_support_cache", f"{app_dir.name}/{sub.name}/{sub2.name}")

    # 5. ~/.cache/<tool> and unknown hidden tool dirs in ~/ (excluding sensitive credential dirs)
    dot_cache = home_path / ".cache"
    for child in iter_subdirs(dot_cache):
        add_candidate(child, "dot_cache", child.name)

    for entry in iter_subdirs(home_path):
        name = entry.name
        if not name.startswith(".") or name == ".cache" or name in SENSITIVE_DOT_DIRS:
            continue
        add_candidate(entry, "hidden_tool_dir", name)

    discovered.sort(key=lambda c: c["size_bytes"], reverse=True)
    return discovered[:150]


def render_summary(inventory: dict[str, Any]) -> str:
    lines: list[str] = [
        "# AI-Cleaner Inventory Summary",
        f"Generated: {inventory['generated_at']}",
        "",
        "## Scanned Roots",
    ]
    for root in inventory["roots"]:
        lines.append(
            f"- **{root['label']}** (`{root['path']}`): "
            f"{fmt_bytes(root['total_size_bytes'])}, {root['total_file_count']} files, "
            f"{len(root['atomic_projects'])} atomic projects, "
            f"{len(root['loose_folders'])} folders with loose files"
        )
        if root["permission_errors"]:
            lines.append(f"  - Permission errors: {len(root['permission_errors'])} (check macOS Files & Folders access)")

    lines.append("")
    lines.append("## Top Atomic Projects (do NOT split internally)")
    all_projects = [p for r in inventory["roots"] for p in r["atomic_projects"]]
    all_projects.sort(key=lambda p: p["size_bytes"], reverse=True)
    if all_projects:
        for p in all_projects[:25]:
            hints = f" | FH: {', '.join(p['fh_hints'])}" if p["fh_hints"] else ""
            lines.append(
                f"- `{p['path']}` [{p['type']}] — {fmt_bytes(p['size_bytes'])}, "
                f"{p['file_count']} files ({p['min_date']}..{p['max_date']}){hints}"
            )
    else:
        lines.append("- None detected")

    lines.append("")
    lines.append("## Heavy Clutter Candidates")
    caches = [c for r in inventory["roots"] for c in r["clutter"]["regenerable_caches"]]
    caches.sort(key=lambda c: c["size_bytes"], reverse=True)
    installers = [i for r in inventory["roots"] for i in r["clutter"]["installers"]]
    archives_unpacked = [
        a for r in inventory["roots"] for a in r["clutter"]["archives"] if a["has_unpacked_sibling"]
    ]
    lines.append(
        f"- Regenerable caches (`node_modules`, Adobe caches, etc.): "
        f"{len(caches)} dirs, {fmt_bytes(sum(c['size_bytes'] for c in caches))}"
    )
    lines.append(
        f"- Installers (`.dmg`, `.pkg`, `.iso`): "
        f"{len(installers)} files, {fmt_bytes(sum(i['size_bytes'] for i in installers))}"
    )
    lines.append(
        f"- Archives with unpacked folder next to them: "
        f"{len(archives_unpacked)} files, {fmt_bytes(sum(a['size_bytes'] for a in archives_unpacked))}"
    )

    sys_caches = inventory.get("discovered_caches") or []
    installed_apps = inventory.get("installed_apps") or []
    if sys_caches:
        lines.append("")
        lines.append("## Discovered System / App / Language Caches (for AI classification)")
        lines.append(
            f"- Total discovered: {len(sys_caches)} folders, "
            f"**{fmt_bytes(sum(c['size_bytes'] for c in sys_caches))}** (stat-only scan; "
            f"detected {len(installed_apps)} installed macOS apps)"
        )
        for c in sys_caches[:20]:
            inst = c.get("likely_installed")
            status = " [APP NOT INSTALLED?]" if inst is False else (" [installed]" if inst is True else "")
            lines.append(
                f"- `{c['path']}` [{c['category']}]{status} — **{fmt_bytes(c['size_bytes'])}**, "
                f"{c['file_count']} files (last modified: {c['last_modified']})"
            )

    dupes = inventory.get("duplicates")
    if dupes:
        lines.append("")
        lines.append("## Duplicates")
        lines.append(
            f"- Total groups: {dupes['total_groups']} "
            f"(cross-volume: {dupes['cross_volume_groups']}), "
            f"reclaimable space: **{fmt_bytes(dupes['total_wasted_bytes'])}**"
        )
        for g in dupes["top_groups"][:10]:
            tag = "[CROSS-VOLUME] " if g["cross_volume"] else ""
            lines.append(
                f"- {tag}{fmt_bytes(g['size_bytes'])} x{g['count']} "
                f"(save {fmt_bytes(g['wasted_bytes'])}): `{'` | `'.join(g['paths'][:3])}`"
            )

    lines.append("")
    lines.append("## Top Chaotic / Loose-File Folders")
    all_loose = [f for r in inventory["roots"] for f in r["loose_folders"]]
    all_loose.sort(key=lambda f: f["direct_size_bytes"], reverse=True)
    for f in all_loose[:20]:
        hints = f" | FH: {', '.join(f['fh_hints'])}" if f["fh_hints"] else ""
        lines.append(
            f"- `{f['path']}` — {f['direct_files']} loose files, "
            f"{fmt_bytes(f['direct_size_bytes'])} ({f['min_date']}..{f['max_date']}){hints}"
        )

    return "\n".join(lines) + "\n"


def load_roots_from_config(config_path: Path) -> tuple[list[tuple[str, Path, bool]], float]:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    real_home = os.path.realpath(os.path.expanduser("~"))
    roots: list[tuple[str, Path, bool]] = []

    target_raw = cfg.get("target_dir")
    if target_raw:
        p = Path(os.path.realpath(os.path.expanduser(target_raw)))
        is_home = str(p) == real_home
        label = "home" if is_home else p.name or "target"
        roots.append((label, p, is_home))
    else:
        # Backward compatibility with legacy two-root configs
        home_raw = cfg.get("home_root")
        if home_raw:
            roots.append(("home", Path(os.path.realpath(os.path.expanduser(home_raw))), True))
        ext_raw = cfg.get("external_disk")
        if ext_raw:
            roots.append(("external_disk", Path(os.path.realpath(os.path.expanduser(ext_raw))), False))

    min_mb = float(cfg.get("min_duplicate_size_mb", 1))
    return roots, min_mb


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-Only single-directory scanner for AI-Cleaner.")
    parser.add_argument("--config", default=str(SCRIPT_DIR / "config.json"), help="Path to config.json")
    parser.add_argument("--target", help="Single target directory to scan (overrides config.json)")
    parser.add_argument("--roots", nargs="*", help="Optional override list of directories to scan")
    parser.add_argument("--output", default=str(SCRIPT_DIR / "inventory.json"), help="Output JSON path")
    parser.add_argument("--summary", default=str(SCRIPT_DIR / "inventory_summary.md"), help="Output Markdown summary path")
    parser.add_argument("--max-tree-depth", type=int, default=3, help="Max folder tree depth to store")
    parser.add_argument("--min-dupe-mb", type=float, default=None, help="Min file size (MB) for duplicate hashing")
    parser.add_argument("--fast-dupes", action="store_true", help="Use fast 3-point sampled hashing for all duplicate candidates (recommended for slow 1 TB USB HDDs)")
    parser.add_argument("--strict-full-dupes", action="store_true", help="Force full SHA-256 even for files > 256 MB")
    parser.add_argument("--min-cache-mb", type=float, default=10.0, help="Min size (MB) for discovered system/app/dev caches in ~/")
    parser.add_argument("--apps-dir", nargs="*", help="Override macOS Applications directories for installed-app matching")
    parser.add_argument("--no-cache-scan", action="store_true", help="Skip Read-Only system/app/dev cache discovery in ~/")
    parser.add_argument("--no-dupes", action="store_true", help="Skip duplicate detection")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress output on stderr")
    args = parser.parse_args()

    roots_spec: list[tuple[str, Path, bool]] = []
    min_dupe_mb = 1.0

    override_dirs = [args.target] if args.target else (args.roots or [])
    if override_dirs:
        real_home = os.path.realpath(os.path.expanduser("~"))
        for idx, raw in enumerate(override_dirs):
            p = Path(os.path.realpath(os.path.expanduser(raw)))
            is_home = str(p) == real_home
            label = "home" if is_home else (p.name if len(override_dirs) == 1 else f"root_{idx + 1}_{p.name}")
            roots_spec.append((label, p, is_home))
    else:
        cfg_path = Path(args.config)
        if not cfg_path.is_file():
            print(f"Error: {cfg_path} not found. Run ./start.sh <dir> or pass --target <dir>.", file=sys.stderr)
            sys.exit(1)
        roots_spec, min_dupe_mb = load_roots_from_config(cfg_path)

    if args.min_dupe_mb is not None:
        min_dupe_mb = args.min_dupe_mb

    min_dupe_bytes = 0 if args.no_dupes else int(min_dupe_mb * 1024 * 1024)
    self_dir = Path(os.path.realpath(SCRIPT_DIR))

    scanned_roots: list[dict[str, Any]] = []
    all_dupe_candidates: list[dict[str, Any]] = []
    discovered_caches: list[dict[str, Any]] = []
    cache_perm_errors: list[str] = []
    installed_apps: list[str] = []

    if not args.no_cache_scan:
        if args.apps_dir is not None:
            app_dirs = [Path(os.path.realpath(os.path.expanduser(d))) for d in args.apps_dir]
        else:
            app_dirs = [Path("/Applications"), Path(os.path.expanduser("~/Applications"))]
        installed_apps = list_installed_apps(app_dirs)

    for label, path, is_home in roots_spec:
        if not path.is_dir():
            print(f"Warning: skipping missing directory: {path}", file=sys.stderr)
            continue
        if not args.quiet:
            print(f"[scan] Starting {label}: {path}", file=sys.stderr, flush=True)
        res = scan_root(
            root_path=path,
            root_label=label,
            is_home=is_home,
            max_tree_depth=args.max_tree_depth,
            min_dupe_bytes=min_dupe_bytes,
            self_dir=self_dir,
            show_progress=not args.quiet,
        )
        all_dupe_candidates.extend(res.pop("dupe_candidates"))
        scanned_roots.append(res)

        if not args.no_cache_scan and (is_home or (path / "Library" / "Caches").is_dir() or (path / ".cache").is_dir()):
            if not args.quiet:
                print(f"[scan] Discovering app/language caches in {path}...", file=sys.stderr, flush=True)
            discovered_caches.extend(
                discover_system_and_tool_caches(
                    path,
                    min_cache_bytes=int(args.min_cache_mb * 1024 * 1024),
                    permission_errors=cache_perm_errors,
                    installed_apps=installed_apps,
                )
            )

    discovered_caches.sort(key=lambda c: c["size_bytes"], reverse=True)

    full_limit = 0 if args.strict_full_dupes else 256 * 1024 * 1024
    duplicates = (
        None
        if args.no_dupes
        else find_duplicates(
            all_dupe_candidates,
            fast_dupes=args.fast_dupes,
            full_hash_limit_bytes=full_limit,
            show_progress=not args.quiet,
        )
    )

    inventory = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "roots": scanned_roots,
        "installed_apps": installed_apps,
        "discovered_caches": discovered_caches,
        "duplicates": duplicates,
    }

    out_path = Path(args.output)
    out_path.write_text(json.dumps(inventory, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary_md = render_summary(inventory)
    summary_path = Path(args.summary)
    summary_path.write_text(summary_md, encoding="utf-8")

    print(f"Inventory written: {out_path}")
    print(f"Summary written:   {summary_path}")
    print()
    print(summary_md)


if __name__ == "__main__":
    main()
