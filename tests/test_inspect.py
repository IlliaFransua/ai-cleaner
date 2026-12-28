#!/usr/bin/env python3
"""Unit tests for inspect.py (clustering + content peeking) and scan.py --fast-dupes."""

import json
import subprocess
import sys
import tempfile
import unicodedata
import unittest
import zipfile
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
INSPECT = WORKSPACE / "inspect_files.py"
SCANNER = WORKSPACE / "scan.py"


class TestInspectAndFastScan(unittest.TestCase):
    def test_cluster_flags_anonymous_files_and_groups_by_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chaos = Path(tmp) / "Downloads"
            chaos.mkdir()
            (chaos / "IMG_4021.png").write_bytes(b"PNGDATA" * 100)
            (chaos / "Untitled-1.psd").write_bytes(b"PSDDATA" * 200)
            (chaos / "final_v2.pdf").write_bytes(b"%PDF-1.4")
            (chaos / "Cafe_Brand_Logo.ai").write_bytes(b"AI" * 150)
            (chaos / "Cafe_Brand_Colors.svg").write_text("<svg></svg>", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(INSPECT), "cluster", str(chaos)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)

            self.assertEqual(data["direct_files_count"], 5)
            anon_names = {Path(item["path"]).name for item in data["needs_content_inspection"]}
            self.assertIn("IMG_4021.png", anon_names)
            self.assertIn("Untitled-1.psd", anon_names)
            self.assertIn("final_v2.pdf", anon_names)
            self.assertNotIn("Cafe_Brand_Logo.ai", anon_names)
            self.assertIn("cafe", data["top_name_tokens"])
            self.assertTrue(len(data["clusters"]) >= 2)

    def test_cluster_handles_macos_nfd_unicode_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            chaos = Path(tmp) / "Chaos"
            chaos.mkdir()
            # macOS APFS/HFS+ stores decomposed NFD names (e.g. Übung, Київ)
            nfd_de = unicodedata.normalize("NFD", "Übung_Typografie.pdf")
            nfd_uk = unicodedata.normalize("NFD", "Київ_Афіша.png")
            (chaos / nfd_de).write_bytes(b"%PDF")
            (chaos / nfd_uk).write_bytes(b"PNG")

            proc = subprocess.run(
                [sys.executable, str(INSPECT), "cluster", str(chaos)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            tokens = json.loads(proc.stdout)["top_name_tokens"]
            self.assertIn("übung", tokens)
            self.assertIn("київ", tokens)

    def test_peek_reads_html_title_and_zip_contents_without_extracting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html = root / "index.html"
            html.write_text("<html><head><title>FH Webdesign Bakery</title></head><body>Hello</body></html>", encoding="utf-8")

            zpath = root / "unknown_archive.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("project_museum/poster.indd", "data")
                zf.writestr("project_museum/Links/hero.jpg", "img")

            proc = subprocess.run(
                [sys.executable, str(INSPECT), "peek", str(html), str(zpath)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reports = json.loads(proc.stdout)
            self.assertEqual(len(reports), 2)
            self.assertEqual(reports[0]["html_title"], "FH Webdesign Bakery")
            self.assertEqual(reports[1]["archive_entry_count"], 2)
            self.assertIn("project_museum/poster.indd", reports[1]["archive_sample_entries"])

    def test_peek_blocks_sensitive_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_f = root / ".env"
            env_f.write_text("SECRET_API_KEY=12345", encoding="utf-8")
            pass_f = root / "Reisepass_Scan.pdf"
            pass_f.write_bytes(b"%PDF-1.4 PRIVATE")
            steu_f = root / "Steuer_2025.txt"
            steu_f.write_text("IBAN DE001234", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(INSPECT), "peek", str(env_f), str(pass_f), str(steu_f)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reports = json.loads(proc.stdout)
            self.assertEqual(len(reports), 3)
            for rep in reports:
                self.assertTrue(rep.get("sensitive_blocked"), f"Must block {rep['name']}")
                self.assertNotIn("text_snippet", rep)
                self.assertNotIn("preview_png", rep)

    def test_scan_fast_dupes_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = root / "A"
            d2 = root / "B"
            d1.mkdir()
            d2.mkdir()
            payload = b"M" * 4096
            (d1 / "clip.mov").write_bytes(payload)
            (d2 / "clip_copy.mov").write_bytes(payload)
            out_json = root / "inv.json"
            out_md = root / "inv.md"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCANNER),
                    "--roots",
                    str(d1),
                    str(d2),
                    "--output",
                    str(out_json),
                    "--summary",
                    str(out_md),
                    "--min-dupe-mb",
                    "0.001",
                    "--fast-dupes",
                    "--quiet",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            inv = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(inv["duplicates"]["cross_volume_groups"], 1)
            self.assertEqual(inv["duplicates"]["top_groups"][0]["match_type"], "sampled_3pt")


if __name__ == "__main__":
    unittest.main()
