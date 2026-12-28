#!/usr/bin/env python3
"""Read-Only folder clustering and content inspection helper for AI-Cleaner (macOS).

Helps classify large chaotic folders (1 TB scale) and anonymous files whose
names do not reveal their project or purpose.

Subcommands:
  cluster <dir>         Group loose files inside one folder by time window,
                        file type family, and shared name tokens; flag
                        anonymous files that need content inspection.
  peek <file> [...]     Read-Only content inspection:
                        - text/code/HTML/SVG/MD: title + snippet
                        - PDF/DOCX/RTF: pdftotext / macOS textutil + mdls
                        - archives (.zip/.tar*): inner file listing (no unpack)
                        - images/design/video (.psd/.ai/.indd/.png/.mov/.pdf):
                          Spotlight metadata (mdls) + Quick Look/sips preview
                          saved inside ai-cleaner/.previews/ for visual reading.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
PREVIEW_DIR = SCRIPT_DIR / ".previews"

TEXT_EXTS = {
    ".txt", ".md", ".html", ".htm", ".css", ".scss", ".js", ".ts", ".jsx", ".tsx",
    ".json", ".xml", ".svg", ".yaml", ".yml", ".csv", ".php", ".py", ".sh", ".sql",
}
DOC_EXTS = {".pdf", ".docx", ".doc", ".rtf", ".odt", ".pages", ".pptx", ".key"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif", ".tif", ".tiff", ".bmp"}
DESIGN_EXTS = {".psd", ".ai", ".indd", ".xd", ".sketch", ".eps", ".fig", ".afdesign", ".afphoto"}
VIDEO_AUDIO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mp3", ".wav", ".m4a", ".aiff"}
ARCHIVE_EXTS = {".zip", ".tar", ".tgz", ".gz", ".rar", ".7z"}

ANONYMOUS_NAME_RE = re.compile(
    r"^(?:"
    r"(?:img|dsc|pxl|vid|mov|mvi|scan|doc|file|photo|foto|image|bild|clip|rec)[_\s-]?\d+|"
    r"(?:screenshot|bildschirmfoto|screen\s*shot|capture|aufnahme)\b|"
    r"(?:untitled|unbenannt|ohne\s*titel|neuer?\s*ordner|new\s*folder|dokument|document|presentation|präsentation)\b|"
    r"(?:(?:final|fertig|test|draft|entwurf|copy|kopie|neu|new|old|alt|v\d+|version)[_\s\d-]*)+$|"
    r"[0-9a-f]{8,}|"
    r"\d{4,}[-_\s\d]*$"
    r")",
    re.IGNORECASE,
)

HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
TOKEN_SPLIT_RE = re.compile(r"[\W_]+")
STOP_TOKENS = {
    "img", "dsc", "png", "jpg", "jpeg", "pdf", "psd", "final", "v1", "v2", "v3",
    "copy", "kopie", "neu", "new", "test", "draft", "untitled", "unbenannt",
    "screenshot", "bildschirmfoto", "screen", "shot", "the", "and", "der", "die", "das",
}


def fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num} B"


SENSITIVE_EXTS = {
    ".env", ".pem", ".p12", ".pfx", ".crt", ".cer", ".der",
    ".jks", ".keystore", ".kdbx", ".keychain", ".ovpn", ".ppk",
}

SENSITIVE_NAME_RE = re.compile(
    r"(?:^|[^a-zA-Z0-9])(?:"
    r"env|dotenv|password\w*|passwort\w*|parol\w*|secret\w*|geheim\w*|"
    r"token\w*|api[_-]?key\w*|credential\w*|private[_-]?key|id_rsa|id_ed25519|"
    r"seed[_-]?phrase|mnemonic|recovery[_-]?phrase|wallet\w*|keystore|"
    r"passport\w*|reisepass\w*|ausweis\w*|personalausweis|aufenthaltstitel|"
    r"steuer\w*|finanzamt|lohnsteuer|kontoauszug|iban|kreditkarte|credit[_-]?card|"
    r"mietvertrag|arbeitsvertrag|krankenkasse|versicherung|arztbrief|befund|"
    r"паспорт\w*|парол\w*|податк\w*|банк\w*|договір|контракт\w*|медичн\w*"
    r")(?:$|[^a-zA-Z0-9])",
    re.IGNORECASE,
)


def is_sensitive_file(filename: str) -> bool:
    low = unicodedata.normalize("NFC", filename).lower()
    p = Path(low)
    if p.name == ".env" or p.name.startswith(".env.") or p.suffix in SENSITIVE_EXTS:
        return True
    if p.suffix == ".key" and any(k in p.stem for k in ("private", "ssh", "gpg", "tls", "ssl", "cert", "secret", "api", "wallet", "seed", "id_")):
        return True
    return bool(SENSITIVE_NAME_RE.search(p.stem))


def classify_family(ext: str) -> str:
    if ext in DESIGN_EXTS:
        return "design_source"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in DOC_EXTS:
        return "document"
    if ext in TEXT_EXTS:
        return "code_or_text"
    if ext in VIDEO_AUDIO_EXTS:
        return "media"
    if ext in ARCHIVE_EXTS:
        return "archive"
    return "other"


def is_anonymous_name(filename: str) -> bool:
    stem = Path(filename).stem.strip()
    if len(stem) <= 3:
        return True
    return bool(ANONYMOUS_NAME_RE.match(stem))


def extract_tokens(filename: str) -> list[str]:
    stem = unicodedata.normalize("NFC", Path(filename).stem).lower()
    raw = [t for t in TOKEN_SPLIT_RE.split(stem) if len(t) >= 3 and not t.isdigit()]
    return [t for t in raw if t not in STOP_TOKENS]


def run_cmd_capture(cmd: list[str], timeout: int = 10) -> str | None:
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout, check=False)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def read_mdls(path: Path) -> dict[str, Any]:
    """Read selected macOS Spotlight metadata via built-in mdls."""
    if not shutil.which("mdls"):
        return {}
    fields = [
        "kMDItemTitle",
        "kMDItemAuthors",
        "kMDItemCreator",
        "kMDItemSubject",
        "kMDItemWhereFroms",
        "kMDItemPixelWidth",
        "kMDItemPixelHeight",
        "kMDItemDurationSeconds",
        "kMDItemContentCreationDate",
        "kMDItemFinderComment",
    ]
    cmd = ["mdls"]
    for f in fields:
        cmd.extend(["-name", f])
    cmd.append(str(path))
    out = run_cmd_capture(cmd, timeout=8)
    if not out:
        return {}

    result: dict[str, Any] = {}
    current_key: str | None = None
    collecting_list: list[str] | None = None

    for line in out.splitlines():
        s = line.strip()
        if collecting_list is not None:
            if s == ")":
                if current_key and collecting_list:
                    result[current_key] = collecting_list[:5]
                collecting_list = None
                current_key = None
            else:
                val = s.rstrip(",").strip().strip('"')
                if val:
                    collecting_list.append(val)
            continue

        if "=" in s:
            key, val = [p.strip() for p in s.split("=", 1)]
            if val == "(null)":
                continue
            if val == "(":
                current_key = key
                collecting_list = []
            else:
                cleaned = val.strip('"')
                if cleaned:
                    result[key] = cleaned
    return result


def generate_preview(path: Path, size_px: int = 1024, preview_dir: Path = PREVIEW_DIR) -> str | None:
    """Generate a compact PNG preview inside preview_dir (Read-Only on original)."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:10]
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem)[:40] or "file"
    target = preview_dir / f"{digest}_{safe_stem}.png"
    if target.is_file() and target.stat().st_size > 0:
        return str(target)

    ext = path.suffix.lower()

    # 1. Try macOS built-in sips for standard images (fastest, clean resize)
    if ext in IMAGE_EXTS and shutil.which("sips"):
        try:
            proc = subprocess.run(
                ["sips", "-Z", str(size_px), "-s", "format", "png", str(path), "--out", str(target)],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                return str(target)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # 2. Try macOS built-in Quick Look thumbnailer (works for .psd, .ai, .indd, .pdf, .key, .mov, etc.)
    if shutil.which("qlmanage"):
        tmp_out = preview_dir / f"_ql_{digest}"
        tmp_out.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(
                ["qlmanage", "-t", "-s", str(size_px), "-o", str(tmp_out), str(path)],
                capture_output=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0:
                pngs = sorted(tmp_out.glob("*.png"))
                if pngs:
                    os.rename(pngs[0], target)
                    try:
                        # Remove only our empty temp subdir if empty
                        if not any(tmp_out.iterdir()):
                            tmp_out.rmdir()
                    except OSError:
                        pass
                    return str(target)
        except (OSError, subprocess.TimeoutExpired):
            pass

    return None


def inspect_archive(path: Path, max_entries: int = 25) -> dict[str, Any]:
    ext = path.suffix.lower()
    names: list[str] = []
    total = 0
    try:
        if ext == ".zip":
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                total = len(infos)
                names = [i.filename for i in infos[:max_entries]]
        elif ext in {".tar", ".tgz", ".gz"}:
            with tarfile.open(path, "r:*") as tf:
                members = tf.getmembers()
                total = len(members)
                names = [m.name for m in members[:max_entries]]
    except Exception as exc:
        return {"archive_error": str(exc)}
    return {"archive_entry_count": total, "archive_sample_entries": names}


def inspect_text_file(path: Path, max_chars: int = 1200) -> dict[str, Any]:
    try:
        raw = path.read_bytes()[: max_chars * 4]
        text = raw.decode("utf-8", errors="replace")[:max_chars]
    except OSError as exc:
        return {"text_error": str(exc)}

    out: dict[str, Any] = {}
    if path.suffix.lower() in {".html", ".htm"}:
        m = HTML_TITLE_RE.search(text)
        if m:
            out["html_title"] = re.sub(r"\s+", " ", m.group(1)).strip()
    snippet = re.sub(r"\s+", " ", text).strip()
    out["text_snippet"] = snippet[:600]
    return out


def inspect_document(path: Path, max_chars: int = 1200) -> dict[str, Any]:
    ext = path.suffix.lower()
    text: str | None = None
    method: str | None = None

    if ext == ".pdf" and shutil.which("pdftotext"):
        text = run_cmd_capture(["pdftotext", "-f", "1", "-l", "2", str(path), "-"], timeout=12)
        if text:
            method = "pdftotext"
    elif ext in {".docx", ".doc", ".rtf", ".odt"} and shutil.which("textutil"):
        text = run_cmd_capture(["textutil", "-convert", "txt", "-stdout", str(path)], timeout=12)
        if text:
            method = "textutil"

    if text:
        cleaned = re.sub(r"\s+", " ", text).strip()
        return {"text_extractor": method, "text_snippet": cleaned[:max_chars]}
    return {}


def cmd_cluster(args: argparse.Namespace) -> None:
    target = Path(os.path.realpath(os.path.expanduser(args.directory)))
    if not target.is_dir():
        print(f"Error: directory not found: {target}", file=sys.stderr)
        sys.exit(1)

    files: list[dict[str, Any]] = []
    subdirs: list[dict[str, Any]] = []
    token_counter: Counter[str] = Counter()

    try:
        entries = list(os.scandir(target))
    except PermissionError:
        print(f"Error: permission denied: {target}", file=sys.stderr)
        sys.exit(1)

    for entry in entries:
        if entry.is_symlink() or entry.name == ".DS_Store":
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if entry.is_dir(follow_symlinks=False):
            subdirs.append({"name": entry.name, "path": entry.path, "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")})
            continue
        if not entry.is_file(follow_symlinks=False):
            continue

        ext = Path(entry.name).suffix.lower() or "<no_ext>"
        dt = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
        ym = dt.strftime("%Y-%m")
        yw = f"{dt.isocalendar().year}-W{dt.isocalendar().week:02d}"
        tokens = extract_tokens(entry.name)
        token_counter.update(tokens)
        sensitive = is_sensitive_file(entry.name)
        anon = False if sensitive else is_anonymous_name(entry.name)

        rec: dict[str, Any] = {
            "name": entry.name,
            "path": entry.path,
            "ext": ext,
            "family": classify_family(ext),
            "size_bytes": st.st_size,
            "date": dt.strftime("%Y-%m-%d"),
            "month": ym,
            "week": yw,
            "tokens": tokens,
            "anonymous": anon,
            "sensitive": sensitive,
        }
        if args.with_mdls:
            md = read_mdls(Path(entry.path))
            if "kMDItemWhereFroms" in md:
                rec["where_from"] = md["kMDItemWhereFroms"]
        files.append(rec)

    # Group files by time window (week or month) + family
    group_key_field = "week" if args.granularity == "week" else "month"
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for f in files:
        grouped[(f[group_key_field], f["family"])].append(f)

    clusters: list[dict[str, Any]] = []
    for (window, family), items in grouped.items():
        items.sort(key=lambda x: x["size_bytes"], reverse=True)
        local_tokens = Counter(t for it in items for t in it["tokens"])
        anon_items = [it for it in items if it["anonymous"]]
        clusters.append(
            {
                "window": window,
                "family": family,
                "file_count": len(items),
                "total_size_bytes": sum(it["size_bytes"] for it in items),
                "total_size_human": fmt_bytes(sum(it["size_bytes"] for it in items)),
                "anonymous_count": len(anon_items),
                "top_name_tokens": [t for t, _ in local_tokens.most_common(6)],
                "sample_files": [it["name"] for it in items[:10]],
                "sample_anonymous_paths": [it["path"] for it in anon_items[:5]],
            }
        )
    clusters.sort(key=lambda c: (c["total_size_bytes"], c["file_count"]), reverse=True)

    anonymous_files = sorted(
        [f for f in files if f["anonymous"]],
        key=lambda x: x["size_bytes"],
        reverse=True,
    )

    result = {
        "directory": str(target),
        "direct_subdirs_count": len(subdirs),
        "direct_subdirs_sample": subdirs[:30],
        "direct_files_count": len(files),
        "direct_files_size_bytes": sum(f["size_bytes"] for f in files),
        "direct_files_size_human": fmt_bytes(sum(f["size_bytes"] for f in files)),
        "top_name_tokens": dict(token_counter.most_common(20)),
        "clusters": clusters[: args.max_clusters],
        "needs_content_inspection": [
            {
                "path": f["path"],
                "size_human": fmt_bytes(f["size_bytes"]),
                "date": f["date"],
                "family": f["family"],
            }
            for f in anonymous_files[:40]
        ],
    }

    print(json.dumps(result, indent=2, ensure_ascii=False))


def cmd_peek(args: argparse.Namespace) -> None:
    reports: list[dict[str, Any]] = []
    for raw in args.files:
        p = Path(os.path.realpath(os.path.expanduser(raw)))
        if not p.is_file():
            reports.append({"path": raw, "error": "File not found"})
            continue

        st = p.stat()
        ext = p.suffix.lower() or "<no_ext>"
        family = classify_family(ext)

        if is_sensitive_file(p.name):
            reports.append(
                {
                    "path": str(p),
                    "name": p.name,
                    "ext": ext,
                    "size_bytes": st.st_size,
                    "size_human": fmt_bytes(st.st_size),
                    "sensitive_blocked": True,
                    "reason": "Content and preview inspection blocked for private/sensitive filename.",
                }
            )
            continue

        info: dict[str, Any] = {
            "path": str(p),
            "name": p.name,
            "ext": ext,
            "family": family,
            "size_bytes": st.st_size,
            "size_human": fmt_bytes(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d"),
        }

        md = read_mdls(p)
        if md:
            info["mdls"] = md

        if ext in TEXT_EXTS:
            info.update(inspect_text_file(p))
        elif ext in DOC_EXTS:
            info.update(inspect_document(p))
        elif ext in ARCHIVE_EXTS:
            info.update(inspect_archive(p))

        if args.preview or ext in (IMAGE_EXTS | DESIGN_EXTS | VIDEO_AUDIO_EXTS) or (ext == ".pdf" and "text_snippet" not in info):
            preview_path = generate_preview(p, size_px=args.preview_size, preview_dir=Path(args.preview_dir))
            if preview_path:
                info["preview_png"] = preview_path

        reports.append(info)

    print(json.dumps(reports, indent=2, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-Only clustering and content inspection helper.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_cluster = sub.add_parser("cluster", help="Cluster loose files inside one chaotic directory")
    p_cluster.add_argument("directory", help="Directory to cluster")
    p_cluster.add_argument("--granularity", choices=["month", "week"], default="month", help="Time window grouping")
    p_cluster.add_argument("--with-mdls", action="store_true", help="Include Spotlight kMDItemWhereFroms (slower)")
    p_cluster.add_argument("--max-clusters", type=int, default=60, help="Max clusters to return")
    p_cluster.set_defaults(func=cmd_cluster)

    p_peek = sub.add_parser("peek", help="Inspect content/metadata/preview of mysterious files")
    p_peek.add_argument("files", nargs="+", help="One or more file paths to inspect")
    p_peek.add_argument("--preview", action="store_true", help="Force generating a PNG preview into .previews/")
    p_peek.add_argument("--preview-size", type=int, default=1024, help="Max preview dimension in px")
    p_peek.add_argument("--preview-dir", default=str(PREVIEW_DIR), help="Directory for generated PNG previews")
    p_peek.set_defaults(func=cmd_peek)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
