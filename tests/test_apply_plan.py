#!/usr/bin/env python3
"""Unit tests for apply_plan.py and generated rollback.py."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
APPLIER = WORKSPACE / "apply_plan.py"


class TestApplyPlan(unittest.TestCase):
    def test_dry_run_execute_sha256_archive_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            desktop = root / "Desktop"
            hdd = root / "ExternalHDD"
            verified_dir = root / "_VERIFIED_ON_HDD"
            trash_dir = root / "_REVIEW_TRASH"
            desktop.mkdir()
            hdd.mkdir()

            # 1. Atomic web project to archive_to_hdd (copy + SHA-256 + move original to _VERIFIED_ON_HDD)
            proj = desktop / "PortfolioSite"
            (proj / "img").mkdir(parents=True)
            (proj / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
            (proj / "img" / "hero.bin").write_bytes(b"IMGDATA" * 100)

            # 2. Loose file to move
            doc = desktop / "brief.pdf"
            doc.write_bytes(b"%PDF-1.4 sample")

            # 3. Installer to quarantine_trash
            dmg = desktop / "OldApp.dmg"
            dmg.write_bytes(b"DMG" * 50)

            cfg_path = root / "config.json"
            cfg_path.write_text(
                json.dumps({"verified_moved_dir_home": str(verified_dir)}),
                encoding="utf-8",
            )

            plan_path = root / "migration_plan.json"
            plan = {
                "schema_version": 1,
                "operations": [
                    {
                        "action": "archive_to_hdd",
                        "src": str(proj),
                        "dst": str(hdd / "Projects" / "PortfolioSite"),
                        "reason": "Archive web project to external HDD",
                        "confidence": 0.95,
                    },
                    {
                        "action": "move",
                        "src": str(doc),
                        "dst": str(root / "Docs" / "brief.pdf"),
                        "reason": "Move client brief",
                        "confidence": 0.92,
                    },
                    {
                        "action": "quarantine_trash",
                        "src": str(dmg),
                        "dst": str(trash_dir / "OldApp.dmg"),
                        "reason": "Old installer",
                        "confidence": 0.99,
                    },
                ],
            }
            plan_path.write_text(json.dumps(plan), encoding="utf-8")

            log_path = root / "executed_log.jsonl"
            rollback_path = root / "rollback.py"

            # Step 1: Dry-run must pass and modify nothing
            dry = subprocess.run(
                [
                    sys.executable,
                    str(APPLIER),
                    "--plan",
                    str(plan_path),
                    "--config",
                    str(cfg_path),
                    "--log",
                    str(log_path),
                    "--rollback",
                    str(rollback_path),
                    "--dry-run",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertTrue(proj.exists())
            self.assertFalse((hdd / "Projects" / "PortfolioSite").exists())
            self.assertFalse(log_path.exists())

            # Step 2: Execute
            exe = subprocess.run(
                [
                    sys.executable,
                    str(APPLIER),
                    "--plan",
                    str(plan_path),
                    "--config",
                    str(cfg_path),
                    "--log",
                    str(log_path),
                    "--rollback",
                    str(rollback_path),
                    "--execute",
                    "--yes",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(exe.returncode, 0, exe.stderr)

            # Verify archive_to_hdd copied + verified + quarantined original (never deleted)
            archived = hdd / "Projects" / "PortfolioSite"
            self.assertTrue((archived / "index.html").is_file())
            self.assertEqual((archived / "img" / "hero.bin").read_bytes(), b"IMGDATA" * 100)
            self.assertFalse(proj.exists())
            verified_copies = list(verified_dir.rglob("index.html"))
            self.assertEqual(len(verified_copies), 1, "Original must be moved to _VERIFIED_ON_HDD, not deleted")

            # Verify move and quarantine
            self.assertTrue((root / "Docs" / "brief.pdf").is_file())
            self.assertFalse(doc.exists())
            self.assertTrue((trash_dir / "OldApp.dmg").is_file())
            self.assertFalse(dmg.exists())
            self.assertTrue(rollback_path.is_file())

            # Step 3: Rollback restores everything cleanly without deleting HDD copy
            rb = subprocess.run(
                [sys.executable, str(rollback_path), "--execute"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(rb.returncode, 0, rb.stderr)
            self.assertTrue((proj / "index.html").is_file())
            self.assertTrue(doc.is_file())
            self.assertTrue(dmg.is_file())
            self.assertTrue((archived / "index.html").is_file(), "Rollback must not delete HDD copy")

    def test_blocks_collision_low_confidence_and_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Proj"
            folder.mkdir()
            inner = folder / "a.txt"
            inner.write_text("hi", encoding="utf-8")
            existing_dst = root / "Existing"
            existing_dst.mkdir()

            plan_path = root / "bad_plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "operations": [
                            {
                                "action": "move",
                                "src": str(folder),
                                "dst": str(existing_dst),
                                "confidence": 0.9,
                            },
                            {
                                "action": "move",
                                "src": str(inner),
                                "dst": str(root / "moved_a.txt"),
                                "confidence": 0.5,
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(APPLIER), "--plan", str(plan_path), "--dry-run"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("dst already exists", proc.stderr)
            self.assertIn("low confidence", proc.stderr)
            self.assertIn("overlapping src", proc.stderr)

    def test_to_sort_allows_low_confidence_while_trash_blocks_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mystery = root / "Untitled.psd"
            mystery.write_bytes(b"PSD")
            plan_path = root / "to_sort_plan.json"
            plan_path.write_text(
                json.dumps(
                    {
                        "operations": [
                            {
                                "action": "to_sort",
                                "src": str(mystery),
                                "dst": str(root / "_TO_SORT" / "2026-12" / "Untitled.psd"),
                                "reason": "Uncertain item for Finder review",
                                "confidence": 0.4,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            ok = subprocess.run(
                [sys.executable, str(APPLIER), "--plan", str(plan_path), "--dry-run"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("routed to _TO_SORT/", ok.stdout)

            bad_trash = root / "bad_trash.json"
            bad_trash.write_text(
                json.dumps(
                    {
                        "operations": [
                            {
                                "action": "quarantine_trash",
                                "src": str(mystery),
                                "dst": str(root / "_REVIEW_TRASH" / "Untitled.psd"),
                                "confidence": 0.4,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            blocked = subprocess.run(
                [sys.executable, str(APPLIER), "--plan", str(bad_trash), "--dry-run"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("low confidence", blocked.stderr)


if __name__ == "__main__":
    unittest.main()
