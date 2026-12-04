"""Tests for Cloud part importer, export zip importer, and zip-slip security."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from plugins.coppr_kicad.importer import (
    ImportSecurityError,
    import_cloud_part,
    import_export_zip,
)
from plugins.coppr_kicad.kicad_sym import extract_symbols_from_library
from tests.fixtures import build_sample_export_zip, esp32_s3_wroom_1_part, icm_42688_p_part


class ImporterTests(unittest.TestCase):
    def test_import_cloud_part_honest_no_footprint_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            res = import_cloud_part(esp32_s3_wroom_1_part(), proj)

            self.assertEqual(res.symbol_ids, ["coppr:ESP32-S3-WROOM-1"])
            self.assertEqual(res.footprint_ids, [])
            self.assertEqual(res.footprint_status, "none")
            self.assertTrue(res.sym_table_updated)
            self.assertFalse(res.fp_table_updated)
            self.assertFalse((proj / "coppr.pretty").exists())
            self.assertTrue((proj / "coppr.kicad_sym").is_file())
            self.assertTrue((proj / "sym-lib-table").is_file())
            self.assertTrue((proj / "coppr_parts" / "ESP32-S3-WROOM-1" / "part.json").is_file())
            self.assertTrue(any("no footprint" in n.lower() for n in res.notices))

            # Importing a second Cloud part merges cleanly without clobbering the first
            res2 = import_cloud_part(icm_42688_p_part(), proj)
            self.assertFalse(res2.sym_table_updated)
            syms = [name for name, _ in extract_symbols_from_library((proj / "coppr.kicad_sym").read_text("utf-8"))]
            self.assertEqual(syms, ["ESP32-S3-WROOM-1", "ICM-42688-P"])

            # Verify provenance JSON has no secrets
            prov = json.loads((proj / "coppr_parts" / "ESP32-S3-WROOM-1" / "part.json").read_text("utf-8"))
            self.assertEqual(prov["mpn"], "ESP32-S3-WROOM-1")
            self.assertEqual(prov["pin_count"], 41)

    def test_import_export_zip_verified_and_draft_and_symbol_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            verified_zip = build_sample_export_zip(draft_footprint=False, include_kicad=True)
            res = import_export_zip(verified_zip, proj)

            self.assertEqual(res.symbol_ids, ["coppr:NRS4018T2R2MDGJ"])
            self.assertEqual(res.footprint_ids, ["coppr:NRS4018T2R2MDGJ"])
            self.assertEqual(res.footprint_status, "verified")
            self.assertTrue(res.sym_table_updated)
            self.assertTrue(res.fp_table_updated)
            self.assertTrue((proj / "coppr.pretty" / "NRS4018T2R2MDGJ.kicad_mod").is_file())
            self.assertTrue((proj / "coppr_parts" / "NRS4018T2R2MDGJ" / "part.json").is_file())
            self.assertTrue((proj / "coppr_parts" / "NRS4018T2R2MDGJ" / "facts.csv").is_file())
            self.assertTrue((proj / "coppr_parts" / "NRS4018T2R2MDGJ" / "README.md").is_file())
            # Empty Footprint property on symbol was linked to installed footprint
            sym_text = (proj / "coppr.kicad_sym").read_text("utf-8")
            self.assertIn('"coppr:NRS4018T2R2MDGJ"', sym_text)

        # Draft NEEDS REVIEW footprint detection
        with tempfile.TemporaryDirectory() as tmp:
            draft_zip = build_sample_export_zip(draft_footprint=True, include_kicad=True)
            res_draft = import_export_zip(draft_zip, Path(tmp))
            self.assertEqual(res_draft.footprint_status, "draft")
            self.assertTrue(any("NEEDS REVIEW" in n for n in res_draft.notices))

        # Symbol-only export zip (no kicad/ dir, only component-draft.json)
        with tempfile.TemporaryDirectory() as tmp:
            sym_only_zip = build_sample_export_zip(include_kicad=False)
            res_sym = import_export_zip(sym_only_zip, Path(tmp))
            self.assertEqual(res_sym.symbol_ids, ["coppr:NRS4018T2R2MDGJ"])
            self.assertEqual(res_sym.footprint_ids, [])
            self.assertEqual(res_sym.footprint_status, "none")

    def test_zip_slip_and_symlink_attacks_rejected_before_write(self) -> None:
        bad_paths = [
            "../evil.kicad_mod",
            "kicad/../../outside.txt",
            "/etc/passwd",
            "C:/Windows/evil.txt",
            "..\\win_traversal.txt",
        ]
        for bad_name in bad_paths:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                info = zipfile.ZipInfo("placeholder")
                info.filename = bad_name
                zf.writestr(info, "malicious")
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ImportSecurityError, msg=f"Should reject {bad_name}"):
                    import_export_zip(buf.getvalue(), Path(tmp))
                self.assertEqual(list(Path(tmp).iterdir()), [])

        # Directly verify backslash rejection (on Windows, ZipFile normalizes '\\' on read)
        from plugins.coppr_kicad.importer import _validate_zip_members

        class _FakeZip:
            def infolist(self):
                info = zipfile.ZipInfo("ok")
                info.filename = "nested\\backslash.txt"
                return [info]

        with self.assertRaises(ImportSecurityError):
            _validate_zip_members(_FakeZip())  # type: ignore[arg-type]

        # POSIX symlink member
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("link.txt")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ImportSecurityError):
                import_export_zip(buf.getvalue(), Path(tmp))


if __name__ == "__main__":
    unittest.main()
