"""Script xac minh goi bang chung vat ly (.qa_evidence) + Quet Secret Redaction.

Thuc thi 6 kiem tra cung theo `docs/08_MULTI_AGENT_SYSTEM_SPEC.md` (Muc 9.3):
1. Du cau truc file theo stage (coder / r1 / r2).
2. Chong Stale Evidence: target_commit_sha == git rev-parse HEAD.
3. Toan ven SHA-256 cho toan bo raw log & artifact trong manifest.
4. Kiem tra ket qua may doc duoc (return_code == 0, JUnit XML tests>0/failures==0/errors==0/skipped==0,
   Vitest JSON, Go test JSON, Playwright network_requests.json & console_errors.json) — KHONG grep chu tho.
5. Secret Redaction Scanner: phat hien >= 1 chuoi bi mat chua che -> FAIL cung.
6. Kiem tra `.gitignore` tai V3_ROOT da loai tru `.qa_evidence/`.

Cach chay:
    python infra/scripts/verify_evidence_packet.py --attempt-dir .qa_evidence/phase_1/P1_T1/attempt_1 ^
        --repo-root . --stage coder
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


SECRET_LEAK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("SPC_ST", re.compile(r"SPC_ST\s*=\s*(?!\[REDACTED\])[^;\s\"'&]{8,}", re.IGNORECASE)),
    ("SPC_EC", re.compile(r"SPC_EC\s*=\s*(?!\[REDACTED\])[^;\s\"'&]{8,}", re.IGNORECASE)),
    ("SVS_REFRESH", re.compile(r"svs_refresh\s*=\s*(?!\[REDACTED\])[^;\s\"'&]{12,}", re.IGNORECASE)),
    ("BEARER_JWT", re.compile(r"Bearer\s+(?!\[REDACTED\])eyJ[A-Za-z0-9\-_\.]{16,}")),
    ("SECRET_ENV", re.compile(r"(?:SVS_MASTER_KEY|SIGNER_POOL_SECRET|X-Internal-Secret|X-Local-Token)\s*[:=]\s*[\"']?(?!\[REDACTED\])[^\s\"',;\}]{8,}", re.IGNORECASE)),
    ("DB_OR_REDIS_PASS", re.compile(r"(?:postgresql(?:\+\w+)?|redis|rediss)://[^:\s/@\"']+:(?!\[REDACTED\])[^@\s\"']{4,}@", re.IGNORECASE)),
    ("AF_AC_ENC_DAT", re.compile(r"af-ac-enc-dat\s*[:=]\s*[\"']?(?!\[REDACTED\])[A-Za-z0-9+/=_\-]{40,}", re.IGNORECASE)),
]

BINARY_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".zip", ".gz", ".mp4", ".exe"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def get_git_head(repo_root: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "UNKNOWN"


def check_junit_xml(xml_path: Path) -> list[str]:
    errs: list[str] = []
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except ET.ParseError as exc:
        return [f"JUnit XML loi cu phap ({xml_path.name}): {exc}"]

    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    if not suites:
        return [f"JUnit XML khong co <testsuite> ({xml_path.name})"]

    total_tests = sum(int(s.attrib.get("tests", 0)) for s in suites)
    total_failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    total_errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    total_skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    if total_tests <= 0:
        errs.append(f"JUnit XML {xml_path.name}: 0 tests collected.")
    if total_failures > 0 or total_errors > 0:
        errs.append(f"JUnit XML {xml_path.name}: failures={total_failures}, errors={total_errors}.")
    if total_skipped > 0:
        errs.append(f"JUnit XML {xml_path.name}: skipped={total_skipped} (cam skip khong duyet).")
    return errs


def check_json_report(json_path: Path) -> list[str]:
    errs: list[str] = []
    text = json_path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        return [f"File JSON rong: {json_path.name}"]

    # Go `test -json` outputs newline-delimited JSON objects
    if "\n" in text and text.lstrip().startswith("{") and not text.rstrip().endswith("]"):
        lines = [ln for ln in text.splitlines() if ln.strip()]
        try:
            events = [json.loads(ln) for ln in lines]
            if events and all(isinstance(e, dict) and "Action" in e for e in events):
                fails = [e for e in events if e.get("Action") == "fail"]
                passes = [e for e in events if e.get("Action") == "pass"]
                if not passes:
                    errs.append(f"Go test JSON {json_path.name}: khong co su kien pass nao.")
                if fails:
                    errs.append(f"Go test JSON {json_path.name}: co {len(fails)} test FAIL.")
                return errs
        except json.JSONDecodeError:
            pass

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [f"JSON khong hop le ({json_path.name}): {exc}"]

    if isinstance(data, dict):
        # Vitest JSON reporter
        if "numTotalTests" in data:
            if int(data.get("numTotalTests", 0)) <= 0:
                errs.append(f"Vitest JSON {json_path.name}: numTotalTests == 0.")
            if int(data.get("numFailedTests", 0)) > 0 or not data.get("success", True):
                errs.append(f"Vitest JSON {json_path.name}: numFailedTests={data.get('numFailedTests')}.")
        # Playwright network_requests.json
        if json_path.name == "network_requests.json":
            dup = int(data.get("duplicate_requests", 0))
            if dup > 0:
                errs.append(f"Playwright {json_path.name}: duplicate_requests={dup} (bat buoc == 0).")
        # Playwright console_errors.json
        if json_path.name == "console_errors.json":
            items = data.get("errors", data.get("console_errors", []))
            if isinstance(items, list) and len(items) > 0:
                errs.append(f"Playwright {json_path.name}: co {len(items)} loi console.")
    elif isinstance(data, list) and json_path.name == "console_errors.json" and len(data) > 0:
        errs.append(f"Playwright {json_path.name}: co {len(data)} loi console.")
    return errs


def verify_packet(attempt_dir: Path, repo_root: Path, stage: str, require_ui: bool, expected_sha: str | None) -> list[str]:
    errors: list[str] = []
    if not attempt_dir.exists() or not attempt_dir.is_dir():
        return [f"Khong tim thay thu muc attempt: {attempt_dir}"]

    # 1. Required files by stage
    manifest_name = "integration_manifest.json" if stage == "r2" else "manifest.json"
    required_files: list[str] = [manifest_name]
    required_nonempty_dirs: list[str] = []

    if stage in ("coder", "r1"):
        required_files.extend(["02_code_diff.patch", "02_changed_files.txt", "03_self_audit_report.md"])
        required_nonempty_dirs.append("04_raw_evidence")
    if stage == "r1":
        required_files.append("05_r1_verdict.md")
        required_nonempty_dirs.append("05_r1_raw_logs")
    if stage == "r2":
        required_files.append("06_r2_final_seal.md")
        required_nonempty_dirs.append("06_r2_raw_logs")

    for req_f in required_files:
        if not (attempt_dir / req_f).is_file():
            errors.append(f"Thieu file bat buoc cho stage '{stage}': {req_f}")
    for req_d in required_nonempty_dirs:
        dpath = attempt_dir / req_d
        if not dpath.is_dir() or not any(dpath.iterdir()):
            errors.append(f"Thieu hoac rong thu muc bang chung bat buoc: {req_d}/")

    manifest_path = attempt_dir / manifest_name
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sha_key = "integration_commit_sha" if stage == "r2" and "integration_commit_sha" in manifest else "target_commit_sha"
        recorded_sha = str(manifest.get(sha_key, "")).strip()
        head_sha = expected_sha or get_git_head(repo_root)
        # 2. Anti-stale commit SHA
        if not recorded_sha or recorded_sha == "UNKNOWN":
            errors.append(f"Manifest thieu '{sha_key}' hop le.")
        elif head_sha != "UNKNOWN" and recorded_sha != head_sha:
            errors.append(f"STALE EVIDENCE: manifest {sha_key}={recorded_sha} != HEAD={head_sha}.")

        # 3. SHA-256 integrity
        file_hashes = manifest.get("file_hashes", {})
        if not isinstance(file_hashes, dict) or not file_hashes:
            errors.append("Manifest khong co bang file_hashes.")
        for rel_path, expected_digest in file_hashes.items():
            target = attempt_dir / rel_path
            if not target.is_file():
                errors.append(f"Thieu file duoc ghi trong manifest.file_hashes: {rel_path}")
            else:
                actual = sha256_file(target)
                if actual != expected_digest:
                    errors.append(f"SHA-256 khong khop cho {rel_path} (expected={expected_digest[:12]}, actual={actual[:12]}).")

        # 4. Command return codes
        commands = manifest.get("commands", {})
        if not isinstance(commands, dict) or not commands:
            errors.append("Manifest khong ghi nhan lenh kiem thu nao trong commands.")
        for cname, cmeta in commands.items():
            rc = cmeta.get("return_code")
            if rc != 0:
                errors.append(f"Lenh '{cname}' that bai voi return_code={rc}.")
            log_rel = cmeta.get("log_file", "")
            if not log_rel or not (attempt_dir / log_rel).is_file():
                errors.append(f"Thieu file log cho lenh '{cname}': {log_rel}")

    # 4b. Machine-readable test reports (JUnit XML, Vitest/Go/Playwright JSON)
    for dname in required_nonempty_dirs:
        dpath = attempt_dir / dname
        if not dpath.is_dir():
            continue
        for fpath in dpath.rglob("*"):
            if not fpath.is_file():
                continue
            if fpath.suffix.lower() == ".xml":
                errors.extend(check_junit_xml(fpath))
            elif fpath.suffix.lower() == ".json":
                errors.extend(check_json_report(fpath))

    if stage == "r2" and require_ui:
        r2_dir = attempt_dir / "06_r2_raw_logs"
        for ui_file in ("network_requests.json", "console_errors.json"):
            if not (r2_dir / ui_file).is_file():
                errors.append(f"Pha co UI bat buoc ton tai 06_r2_raw_logs/{ui_file}.")

    # 5. Secret Redaction Scanner across entire attempt_dir
    for fpath in attempt_dir.rglob("*"):
        if not fpath.is_file() or fpath.suffix.lower() in BINARY_EXTS:
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        rel = fpath.relative_to(attempt_dir).as_posix()
        for sname, spat in SECRET_LEAK_PATTERNS:
            if spat.search(text):
                errors.append(f"SECRET LEAK [{sname}] chua duoc redact trong {rel}.")

    # 6. .gitignore check
    gi_path = repo_root / ".gitignore"
    if not gi_path.is_file():
        errors.append("Thieu file .gitignore tai V3_ROOT.")
    else:
        gi_text = gi_path.read_text(encoding="utf-8", errors="replace")
        if ".qa_evidence" not in gi_text:
            errors.append(".gitignore tai V3_ROOT chua loai tru '.qa_evidence/'.")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify V3 evidence packet integrity & secret redaction.")
    parser.add_argument("--attempt-dir", required=True)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--stage", choices=["coder", "r1", "r2"], required=True)
    parser.add_argument("--require-ui", action="store_true", help="Bat buoc co network_requests.json & console_errors.json")
    parser.add_argument("--expected-sha", default=None, help="Commit SHA ky vong (mac dinh: git rev-parse HEAD)")
    args = parser.parse_args(argv)

    errors = verify_packet(
        Path(args.attempt_dir).resolve(),
        Path(args.repo_root).resolve(),
        args.stage,
        args.require_ui,
        args.expected_sha,
    )
    if errors:
        print(f"[verify_evidence_packet] FAIL stage={args.stage} errors={len(errors)}")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"[verify_evidence_packet] PASS stage={args.stage} dir={args.attempt_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
