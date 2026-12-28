#!/usr/bin/env python3
"""Unit tests for scan.py (Read-Only FH Web Design scanner)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
SCANNER = WORKSPACE / "scan.py"


class TestScanner(unittest.TestCase):
    def test_detects_atomic_projects_clutter_and_cross_volume_dupes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "fake_home"
            hdd_dir = tmp_path / "fake_hdd"
            out_json = tmp_path / "inventory.json"
            out_md = tmp_path / "inventory_summary.md"

            # Desktop with loose files + stray index.html (must NOT turn Desktop into atomic project!)
            desktop = home_dir / "Desktop"
            desktop.mkdir(parents=True)
            (desktop / "index.html").write_text("<html></html>", encoding="utf-8")
            (desktop / "Bildschirmfoto_WS22.png").write_bytes(b"A" * 2048)

            # Atomic web project with node_modules
            web_proj = home_dir / "Projects" / "WS22_Webdesign_Portfolio"
            (web_proj / "node_modules" / "pkg").mkdir(parents=True)
            (web_proj / "package.json").write_text('{"name":"portfolio"}', encoding="utf-8")
            (web_proj / "node_modules" / "pkg" / "bundle.js").write_bytes(b"N" * 4096)

            # Atomic InDesign package
            indd_proj = hdd_dir / "FH_Sem03_Typografie"
            (indd_proj / "Links").mkdir(parents=True)
            (indd_proj / "Document fonts").mkdir(parents=True)
            (indd_proj / "magazin.indd").write_bytes(b"I" * 1024)

            # macOS bundle
            bundle = hdd_dir / "Presentation.key"
            bundle.mkdir(parents=True)
            (bundle / "index.apxl").write_bytes(b"K" * 512)

            # Installer & unpacked archive pair
            downloads = home_dir / "Downloads"
            downloads.mkdir(parents=True)
            (downloads / "FigmaInstaller.dmg").write_bytes(b"D" * 3000)
            (downloads / "IconsPack.zip").write_bytes(b"Z" * 2000)
            (downloads / "IconsPack").mkdir()
            (downloads / "IconsPack" / "icon.svg").write_text("<svg/>", encoding="utf-8")

            # Cross-volume exact duplicate (>= 1 KB via --min-dupe-mb 0.001)
            payload = b"X" * 5000
            (desktop / "Bachelorarbeit_Final.pdf").write_bytes(payload)
            (hdd_dir / "Bachelorarbeit_Final_copy.pdf").write_bytes(payload)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCANNER),
                    "--roots",
                    str(home_dir),
                    str(hdd_dir),
                    "--output",
                    str(out_json),
                    "--summary",
                    str(out_md),
                    "--min-dupe-mb",
                    "0.001",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            inv = json.loads(out_json.read_text(encoding="utf-8"))

            projects = [p for r in inv["roots"] for p in r["atomic_projects"]]
            by_name = {Path(p["path"]).name: p for p in projects}

            self.assertNotIn("Desktop", by_name, "Desktop must not be marked as an atomic project")
            self.assertIn("WS22_Webdesign_Portfolio", by_name)
            self.assertEqual(by_name["WS22_Webdesign_Portfolio"]["type"], "web_project")
            self.assertIn("ws22", by_name["WS22_Webdesign_Portfolio"]["fh_hints"])
            self.assertEqual(len(by_name["WS22_Webdesign_Portfolio"]["regenerable_caches"]), 1)

            self.assertIn("FH_Sem03_Typografie", by_name)
            self.assertEqual(by_name["FH_Sem03_Typografie"]["type"], "design_package")

            self.assertIn("Presentation.key", by_name)
            self.assertEqual(by_name["Presentation.key"]["type"], "macos_bundle")

            installers = [i for r in inv["roots"] for i in r["clutter"]["installers"]]
            self.assertEqual(len(installers), 1)
            self.assertTrue(installers[0]["path"].endswith("FigmaInstaller.dmg"))

            archives = [a for r in inv["roots"] for a in r["clutter"]["archives"]]
            self.assertEqual(len(archives), 1)
            self.assertTrue(archives[0]["has_unpacked_sibling"])

            dupes = inv["duplicates"]
            self.assertEqual(dupes["cross_volume_groups"], 1)
            self.assertEqual(dupes["top_groups"][0]["wasted_bytes"], 5000)

    def test_discovers_unknown_app_and_language_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_home = tmp_path / "home"
            (fake_home / "Library" / "Caches" / "Unknown3DApp").mkdir(parents=True)
            (fake_home / "Library" / "Caches" / "Unknown3DApp" / "blob.bin").write_bytes(b"C" * 5000)
            (fake_home / "Library" / "Application Support" / "Adobe" / "Common" / "Media Cache Files").mkdir(parents=True)
            (fake_home / "Library" / "Application Support" / "Adobe" / "Common" / "Media Cache Files" / "a.cfa").write_bytes(b"M" * 6000)
            (fake_home / ".gradle" / "caches").mkdir(parents=True)
            (fake_home / ".gradle" / "caches" / "dep.jar").write_bytes(b"G" * 4000)
            # Sensitive dir must NEVER be discovered as a cache
            (fake_home / ".ssh").mkdir(parents=True)
            (fake_home / ".ssh" / "id_ed25519").write_bytes(b"S" * 9000)

            out_json = tmp_path / "inv.json"
            out_md = tmp_path / "inv.md"
            fake_apps = tmp_path / "Applications"
            (fake_apps / "Adobe Illustrator 2025.app").mkdir(parents=True)
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCANNER),
                    "--roots",
                    str(fake_home),
                    "--apps-dir",
                    str(fake_apps),
                    "--output",
                    str(out_json),
                    "--summary",
                    str(out_md),
                    "--min-cache-mb",
                    "0.001",
                    "--no-dupes",
                    "--quiet",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            inv = json.loads(out_json.read_text(encoding="utf-8"))
            by_tool = {c["app_or_tool"]: c for c in inv["discovered_caches"]}
            self.assertIn("Unknown3DApp", by_tool)
            self.assertIn("Adobe/Common/Media Cache Files", by_tool)
            self.assertIn(".gradle", by_tool)
            self.assertNotIn(".ssh", by_tool)
            self.assertEqual(inv["installed_apps"], ["Adobe Illustrator 2025"])
            self.assertTrue(by_tool["Adobe/Common/Media Cache Files"]["likely_installed"])
            self.assertFalse(by_tool["Unknown3DApp"]["likely_installed"])
            self.assertIsNone(by_tool[".gradle"]["likely_installed"])

    def test_single_target_dir_config_skips_output_buckets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "disk"
            (target / "Desktop").mkdir(parents=True)
            (target / "Desktop" / "note.txt").write_text("hi", encoding="utf-8")
            (target / "_REVIEW_TRASH").mkdir()
            (target / "_REVIEW_TRASH" / "old.dmg").write_bytes(b"D" * 1000)
            (target / "_TO_SORT" / "2026-12").mkdir(parents=True)
            (target / "_TO_SORT" / "2026-12" / "mystery.psd").write_bytes(b"P" * 1000)

            cfg = tmp_path / "config.json"
            cfg.write_text(json.dumps({"target_dir": str(target)}), encoding="utf-8")
            out_json = tmp_path / "inv.json"
            out_md = tmp_path / "inv.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCANNER),
                    "--config",
                    str(cfg),
                    "--output",
                    str(out_json),
                    "--summary",
                    str(out_md),
                    "--no-dupes",
                    "--no-cache-scan",
                    "--quiet",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            inv = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(len(inv["roots"]), 1)
            self.assertEqual(inv["roots"][0]["total_file_count"], 1)
            self.assertEqual(len(inv["roots"][0]["clutter"]["installers"]), 0)


if __name__ == "__main__":
    unittest.main()
