"""Bo kiem thu tu dong xac minh 4 script kiem toan Pha 0.5 hoat dong chinh xac 100%.

Chay bang:
    python -m unittest infra/scripts/test_audit_tooling.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parent
V3_ROOT = SCRIPTS_DIR.parents[1]


class TestAuditTooling(unittest.TestCase):
    def test_run_logged_cmd_and_verify_packet_with_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt = Path(tmp) / "attempt_1"
            attempt.mkdir(parents=True, exist_ok=True)
            (attempt / "02_code_diff.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")
            (attempt / "02_changed_files.txt").write_text("docs/README.md\n", encoding="utf-8")
            (attempt / "03_self_audit_report.md").write_text("# Self-Audit PASS\n", encoding="utf-8")

            junit_path = attempt / "04_raw_evidence" / "unit.xml"
            junit_path.parent.mkdir(parents=True, exist_ok=True)
            junit_path.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<testsuite name="pytest" tests="3" failures="0" errors="0" skipped="0"></testsuite>\n',
                encoding="utf-8",
            )

            # Lenh in ra secret gia lap -> run_logged_cmd phai tu dong redact thanh [REDACTED]
            helper = Path(tmp) / "emit_secret.py"
            helper.write_text(
                'print("Cookie: SPC_ST=SuperSecretShopeeToken123456; Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def")\n'
                'print("test_validation_error PASSED status=FAILED_handled")\n',
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "run_logged_cmd.py"),
                    "--attempt-dir",
                    str(attempt),
                    "--repo-root",
                    str(V3_ROOT),
                    "--name",
                    "smoke_unit",
                    "--artifact",
                    str(junit_path),
                    "--",
                    sys.executable,
                    str(helper),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            log_text = (attempt / "04_raw_evidence" / "smoke_unit.log").read_text(encoding="utf-8")
            self.assertIn("SPC_ST=[REDACTED]", log_text)
            self.assertNotIn("SuperSecretShopeeToken123456", log_text)
            self.assertIn("Bearer [REDACTED]", log_text)

            # Verify packet phai PASS (khong bi false positive boi chu 'error' / 'FAILED' trong stdout)
            vproc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "verify_evidence_packet.py"),
                    "--attempt-dir",
                    str(attempt),
                    "--repo-root",
                    str(V3_ROOT),
                    "--stage",
                    "coder",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(vproc.returncode, 0, vproc.stdout + vproc.stderr)

            # Co tinh nhai secret tran vao file -> verify_evidence_packet phai CHAN CUNG (exit 1)
            (attempt / "03_self_audit_report.md").write_text("Leaked SPC_ST=RawSecretShouldFail99999\n", encoding="utf-8")
            vproc_leak = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "verify_evidence_packet.py"),
                    "--attempt-dir",
                    str(attempt),
                    "--repo-root",
                    str(V3_ROOT),
                    "--stage",
                    "coder",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(vproc_leak.returncode, 1)
            self.assertIn("SECRET LEAK", vproc_leak.stdout)

    def test_static_audit_ast_pydantic_field_and_rules(self) -> None:
        sys.path.insert(0, str(SCRIPTS_DIR))
        import static_audit  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Pydantic Field(...) & Exception subclass KHONG bi danh oan la stub; ham rong that PHAI bi bat
            py_file = root / "sample.py"
            py_file.write_text(
                "from pydantic import BaseModel, Field\n"
                "class MyErr(Exception):\n    pass\n"
                "class GoodSchema(BaseModel):\n    video_id: str = Field(...)\n    item_id: int\n"
                "def real_stub():\n    pass\n"
                "def real_impl():\n    return 1\n",
                encoding="utf-8",
            )
            stub_v = static_audit.check_python_stubs_ast(py_file, "backend/app/sample.py")
            self.assertEqual(len(stub_v), 1)
            self.assertIn("real_stub", stub_v[0]["message"])

            id_v = static_audit.check_64bit_ids_in_schemas(py_file, "backend/app/schemas/sample.py")
            self.assertEqual(len(id_v), 1)
            self.assertIn("item_id", id_v[0]["message"])

    def test_static_audit_passes_clean_baseline_repo(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "static_audit.py"),
                "--repo-root",
                str(V3_ROOT),
                "--role",
                "r2",
                "--base-ref",
                "NONE",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
