#!/usr/bin/env python3
"""Single-directory rehearsal sandbox generator for AI-Cleaner (runs safely in /tmp).

Creates one realistic chaotic designer folder in /tmp/ai-cleaner-demo containing:
- atomic web, InDesign, Premiere projects & macOS Keynote bundle
- unknown app/language caches (Adobe, Figma, Blender, Xcode, pip, gradle)
- installers (.dmg), unpacked archive (.zip), anonymous files (PNG/PDF/PSD)
- exact duplicates inside the directory
"""

from __future__ import annotations

import argparse
import json
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DEMO_DIR = Path("/tmp/ai-cleaner-demo")


def make_valid_png(width: int = 64, height: int = 64, rgb: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        c = ctype + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw_rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_rows))
        + chunk(b"IEND", b"")
    )


def make_minimal_pdf(text: str) -> bytes:
    safe = text.replace("(", "[").replace(")", "]")
    stream = f"BT /F1 18 Tf 50 700 Td ({safe}) Tj ET".encode("ascii", errors="replace")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def build_sandbox(demo_dir: Path) -> Path:
    if demo_dir.exists():
        idx = 2
        while (demo_dir.parent / f"{demo_dir.name}-{idx}").exists():
            idx += 1
        demo_dir = demo_dir.parent / f"{demo_dir.name}-{idx}"

    demo_dir.mkdir(parents=True)

    # 1. Chaotic Desktop
    desktop = demo_dir / "Desktop"
    desktop.mkdir()
    (desktop / "index.html").write_text("<html><head><title>Coffee Shop Landing</title></head><body>Hi</body></html>", encoding="utf-8")
    (desktop / "IMG_4021.png").write_bytes(make_valid_png(128, 128, (210, 80, 60)))
    (desktop / "Bildschirmfoto_2024.png").write_bytes(make_valid_png(128, 128, (40, 170, 120)))
    (desktop / "final_v2.pdf").write_bytes(make_minimal_pdf("Webdesign Briefing - Bakery Redesign"))
    (desktop / "Untitled-1.psd").write_bytes(b"8BPS" + b"\x00" * 4096)

    # 2. Chaotic Downloads (installers, unpacked zip, unknown zip, duplicate)
    downloads = demo_dir / "Downloads"
    downloads.mkdir()
    (downloads / "AdobeCreativeCloud.dmg").write_bytes(b"DMG" * 20000)
    (downloads / "IconsPack.zip").write_bytes(b"PK\x03\x04" + b"Z" * 15000)
    (downloads / "IconsPack").mkdir()
    (downloads / "IconsPack" / "arrow.svg").write_text("<svg></svg>", encoding="utf-8")
    with zipfile.ZipFile(downloads / "archive_001.zip", "w") as zf:
        zf.writestr("Museum_Exhibition/poster.indd", "indd-mock")
        zf.writestr("Museum_Exhibition/Links/statue.jpg", "jpg-mock")

    # 3. Atomic projects scattered in different places
    cafe = demo_dir / "Desktop" / "Cafe_Website"
    (cafe / "img").mkdir(parents=True)
    (cafe / "node_modules" / "bundler").mkdir(parents=True)
    (cafe / "package.json").write_text('{"name":"cafe-site"}', encoding="utf-8")
    (cafe / "index.html").write_text("<h1>Cafe</h1>", encoding="utf-8")
    (cafe / "img" / "logo.png").write_bytes(make_valid_png(64, 64, (90, 50, 20)))
    (cafe / "node_modules" / "bundler" / "big.js").write_bytes(b"J" * 300000)

    indd = demo_dir / "Documents" / "Editorial_Magazine"
    (indd / "Links").mkdir(parents=True)
    (indd / "Document fonts").mkdir(parents=True)
    (indd / "magazine.indd").write_bytes(b"INDD" * 5000)
    (indd / "Links" / "cover.png").write_bytes(make_valid_png(64, 64, (20, 20, 20)))

    video = demo_dir / "Documents" / "Promo_Video_Project"
    (video / "Adobe Premiere Pro Auto-Save").mkdir(parents=True)
    (video / "promo.prproj").write_bytes(b"<PremiereData/>")
    (video / "Adobe Premiere Pro Auto-Save" / "auto1.prproj").write_bytes(b"A" * 200000)

    bundle = demo_dir / "Documents" / "Portfolio_Slides.key"
    bundle.mkdir(parents=True)
    (bundle / "index.apxl").write_bytes(b"KEY" * 1000)

    # 4. Exact duplicate inside the directory
    big_video = b"MOVDATA" * 30000
    (downloads / "Hero_Showreel.mov").write_bytes(big_video)
    (demo_dir / "Old_Backup").mkdir()
    (demo_dir / "Old_Backup" / "Hero_Showreel_copy.mov").write_bytes(big_video)

    # 5. Unknown App & Programming Language Caches
    for rel, size in [
        ("Library/Caches/Adobe/IllustratorCache.bin", 450000),
        ("Library/Caches/com.figma.Desktop/GPUCache.bin", 280000),
        ("Library/Caches/BlenderRenderCache/frame.exr", 320000),
        ("Library/Application Support/Adobe/Common/Media Cache Files/clip.cfa", 600000),
        ("Library/Developer/Xcode/DerivedData/AppBuild.bin", 350000),
        (".cache/pip/wheel.whl", 220000),
        (".gradle/caches/deps.jar", 260000),
    ]:
        p = demo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"C" * size)

    return demo_dir


def run_self_check(demo_dir: Path) -> None:
    inv_json = demo_dir / "_test_inventory.json"
    inv_md = demo_dir / "_test_inventory_summary.md"

    print("\n[1/4] Running scan.py (--target + --fast-dupes + dynamic cache discovery)...")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "scan.py"),
            "--target",
            str(demo_dir),
            "--output",
            str(inv_json),
            "--summary",
            str(inv_md),
            "--min-dupe-mb",
            "0.1",
            "--min-cache-mb",
            "0.1",
            "--fast-dupes",
            "--quiet",
        ],
        check=True,
    )
    inv = json.loads(inv_json.read_text(encoding="utf-8"))
    print(f"  -> Atomic projects detected: {sum(len(r['atomic_projects']) for r in inv['roots'])}")
    print(f"  -> Discovered app/lang caches: {len(inv['discovered_caches'])}")
    print(f"  -> Duplicate groups: {inv['duplicates']['total_groups']}")

    print("\n[2/4] Running inspect_files.py cluster + peek on Desktop...")
    cluster_out = subprocess.check_output(
        [sys.executable, str(SCRIPT_DIR / "inspect_files.py"), "cluster", str(demo_dir / "Desktop")],
        text=True,
    )
    cluster_data = json.loads(cluster_out)
    print(f"  -> Desktop loose files: {cluster_data['direct_files_count']}, flagged anonymous: {len(cluster_data['needs_content_inspection'])}")

    peek_out = subprocess.check_output(
        [
            sys.executable,
            str(SCRIPT_DIR / "inspect_files.py"),
            "peek",
            "--preview-dir",
            str(demo_dir / "_test_previews"),
            str(demo_dir / "Desktop" / "index.html"),
            str(demo_dir / "Desktop" / "IMG_4021.png"),
            str(demo_dir / "Downloads" / "archive_001.zip"),
        ],
        text=True,
    )
    for item in json.loads(peek_out):
        extra = item.get("html_title") or item.get("preview_png") or item.get("archive_sample_entries")
        print(f"  -> Peek {item['name']}: {extra}")

    print("\n[3/4] Running apply_plan.py (--dry-run -> --execute) into Projects/, _TO_SORT/, _REVIEW_TRASH/...")
    plan_path = demo_dir / "_test_plan.json"
    log_path = demo_dir / "_test_log.jsonl"
    rb_path = demo_dir / "_test_rollback.py"

    plan_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "operations": [
                    {
                        "action": "move",
                        "src": str(demo_dir / "Desktop" / "Cafe_Website"),
                        "dst": str(demo_dir / "Projects" / "Cafe_Website"),
                        "reason": "Move atomic web project into Projects/",
                        "confidence": 0.96,
                    },
                    {
                        "action": "quarantine_trash",
                        "src": str(demo_dir / "Downloads" / "AdobeCreativeCloud.dmg"),
                        "dst": str(demo_dir / "_REVIEW_TRASH" / "AdobeCreativeCloud.dmg"),
                        "reason": "Old DMG installer",
                        "confidence": 0.99,
                    },
                    {
                        "action": "to_sort",
                        "src": str(demo_dir / "Desktop" / "Untitled-1.psd"),
                        "dst": str(demo_dir / "_TO_SORT" / "2026-12" / "Untitled-1.psd"),
                        "reason": "Uncertain PSD routed to _TO_SORT/ for visual review",
                        "confidence": 0.45,
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "apply_plan.py"),
            "--plan",
            str(plan_path),
            "--log",
            str(log_path),
            "--rollback",
            str(rb_path),
            "--dry-run",
        ],
        check=True,
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "apply_plan.py"),
            "--plan",
            str(plan_path),
            "--log",
            str(log_path),
            "--rollback",
            str(rb_path),
            "--execute",
            "--yes",
        ],
        check=True,
    )

    print("\n[4/4] Running rollback --execute to restore demo state...")
    subprocess.run([sys.executable, str(rb_path), "--execute"], check=True)
    print("\nALL 4 PIPELINE STAGES PASSED CLEANLY!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a single-directory /tmp rehearsal sandbox for AI-Cleaner.")
    parser.add_argument("--dir", default=str(DEFAULT_DEMO_DIR), help="Target directory in /tmp (ignored with --self-check)")
    parser.add_argument("--self-check", action="store_true", help="Run automated end-to-end check in an auto-cleaned temp directory")
    args = parser.parse_args()

    if args.self_check:
        with tempfile.TemporaryDirectory(prefix="ai-cleaner-selfcheck-") as tmp:
            demo_dir = build_sandbox(Path(tmp) / "sandbox")
            print(f"Running self-check in auto-cleaned temp dir: {demo_dir}")
            run_self_check(demo_dir)
        print("Temporary self-check directory cleaned up automatically.")
        return

    demo_dir = build_sandbox(Path(args.dir))
    print(f"Demo sandbox created at: {demo_dir}")
    print("\nTo rehearse with agy right now:")
    print(f"  ./start.sh {demo_dir}")


if __name__ == "__main__":
    main()
