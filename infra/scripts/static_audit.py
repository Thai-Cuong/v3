"""Script kiem toan tinh 10 luat cung bang Python AST cho Shopee Video Studio V3.

Thuc thi theo dac ta Design Lock v3 trong `docs/08_MULTI_AGENT_SYSTEM_SPEC.md` (Muc 9.2):
1. Owned Paths Enforcement (chuan hoa tu V3_ROOT, cam Coder cham acceptance/e2e/docs/audit scripts)
2. Blacklist AGENTS.md (DEV_AUTH_BYPASS, creator.shopee.vn, minmintool.site, uiautomator, adb nodaemon)
3. Anti-Stub bang Python AST (bo qua Exception/Protocol/abstractmethod/overload/Pydantic Field(...)) + TODO/FIXME
4. Khoa tien to API duy nhat (/api/v3/..., cam /api/v1, /api/v2 trong routers)
5. Khoa bao mat DB migration 001 (24 ENABLE+FORCE RLS, 10 SECURITY DEFINER [7 Core + 3 Admin], failed_attempts,
   UNIQUE(spc_u), UNIQUE(user_id, device_machine_id, asset_id), Composite FK, rotated_at, DRYRUN_OK/QUEUED)
6. Chong luu cookie plain-text, uvloop Windows marker (sys_platform != 'win32') & CAM Alpine Python
7. Anti-Skip trong tests (khong cho skip/xfail neu khong co `# COR_APPROVED_SKIP:`)
8. Khoa 64-bit ID kieu `str` bang Python AST trong `backend/app/schemas/`
9. Khoa bo `hashicorp/yamux` va yeu cau `bogdanfinn/fhttp` + `bogdanfinn/utls` tren `desktop/go.mod`
10. Khoa CRLF cho `START_V3_LOCAL.bat`

Cach chay:
    python infra/scripts/static_audit.py --repo-root . --contract .qa_evidence/phase_1/P1_T1/01_input_contract.md ^
        --role coder --base-ref <base_commit_sha> --out .qa_evidence/phase_1/P1_T1/attempt_1/04_raw_evidence/static_audit.json
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


PROTECTED_AUDIT_SCRIPTS = {
    "infra/scripts/run_logged_cmd.py",
    "infra/scripts/static_audit.py",
    "infra/scripts/verify_evidence_packet.py",
    "infra/scripts/export_openapi.py",
}

BLACKLIST_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("DEV_AUTH_BYPASS", re.compile(r"\bDEV_AUTH_BYPASS\b")),
    ("creator.shopee.vn", re.compile(r"creator\.shopee\.vn", re.IGNORECASE)),
    ("minmintool.site", re.compile(r"minmintool\.site", re.IGNORECASE)),
    ("uiautomator", re.compile(r"\buiautomator\b", re.IGNORECASE)),
    ("adb_nodaemon", re.compile(r"adb\s+server\s+nodaemon", re.IGNORECASE)),
]

REQUIRED_SEC_DEFINER_FUNCS = [
    "lookup_user_session_by_hash",
    "authenticate_desktop_device",
    "get_runnable_publish_jobs",
    "recover_stale_running_publish_jobs",
    "recover_stale_background_jobs",
    "cleanup_expired_records",
    "reset_all_desktop_devices_offline",
    "admin_list_users_overview",
    "admin_get_usage_summary",
    "admin_update_plan",
]

ID_64BIT_FIELDS = {
    "video_id",
    "product_id",
    "item_id",
    "shop_id",
    "post_id",
    "spc_u",
    "affiliate_id",
}

SKIP_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"@pytest\.mark\.skip\b"),
    re.compile(r"@pytest\.mark\.xfail\b"),
    re.compile(r"\bpytest\.skip\s*\("),
    re.compile(r"\b(?:test|it|describe)\.skip\s*\("),
    re.compile(r"\bx(?:it|test|describe)\s*\("),
]


def normalize_path(p: str) -> str:
    clean = p.strip().replace("\\", "/").lstrip("./")
    if clean.startswith("v3/"):
        clean = clean[3:]
    return clean


def expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]+)\}", pattern)
    if not match:
        return [pattern]
    prefix = pattern[: match.start()]
    suffix = pattern[match.end() :]
    out: list[str] = []
    for opt in match.group(1).split(","):
        out.extend(expand_braces(prefix + opt.strip() + suffix))
    return out


def match_owned(rel_path: str, owned_patterns: list[str]) -> bool:
    norm = normalize_path(rel_path)
    for raw_pat in owned_patterns:
        pat = normalize_path(raw_pat)
        for expanded in expand_braces(pat):
            if expanded.endswith("/"):
                if norm.startswith(expanded):
                    return True
            elif expanded.endswith("/*"):
                base = expanded[:-1]
                if norm.startswith(base):
                    return True
            if fnmatch.fnmatch(norm, expanded):
                return True
    return False


def parse_owned_paths_from_contract(contract_path: Path) -> list[str]:
    text = contract_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    in_section = False
    patterns: list[str] = []
    for line in lines:
        stripped = line.strip()
        if re.search(r"Owned\s+Paths", stripped, re.IGNORECASE) and (
            stripped.startswith("#") or stripped.startswith("-") or stripped.startswith("**")
        ):
            in_section = True
            for tok in re.findall(r"`([^`]+)`", stripped):
                if "/" in tok or "." in tok:
                    patterns.append(tok)
            continue
        if in_section:
            if stripped.startswith("#") or re.search(r"Forbidden\s+Paths|Yêu cầu|Test Cases", stripped, re.IGNORECASE):
                if patterns:
                    break
            if stripped.startswith(("-", "*")):
                for tok in re.findall(r"`([^`]+)`", stripped):
                    patterns.append(tok)
    return [normalize_path(p) for p in patterns if p.strip()]


def run_git(repo_root: Path, args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout.strip()


def get_changed_files(repo_root: Path, base_ref: str | None) -> list[str]:
    if base_ref and base_ref.upper() != "NONE":
        rc, out = run_git(repo_root, ["diff", "--name-only", f"{base_ref}..HEAD"])
        if rc == 0:
            return [normalize_path(line) for line in out.splitlines() if line.strip()]
    rc, out = run_git(repo_root, ["ls-files"])
    if rc == 0:
        return [normalize_path(line) for line in out.splitlines() if line.strip()]
    return []


def check_python_stubs_ast(file_path: Path, rel_path: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    source = file_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        violations.append({"rule": "R3_AST_PARSE", "file": rel_path, "line": exc.lineno or 0, "message": f"SyntaxError: {exc.msg}"})
        return violations

    def is_skip_class(cls_node: ast.ClassDef) -> bool:
        for base in cls_node.bases:
            b_str = ast.unparse(base) if hasattr(ast, "unparse") else ""
            if any(k in b_str for k in ("Exception", "Error", "Protocol", "ABC")):
                return True
        return False

    def is_abstract_or_overload(fn_node: ast.AST) -> bool:
        decs = getattr(fn_node, "decorator_list", [])
        for d in decs:
            d_str = ast.unparse(d) if hasattr(ast, "unparse") else ""
            if any(k in d_str for k in ("abstractmethod", "overload")):
                return True
        return False

    def body_is_stub(body: list[ast.stmt]) -> bool:
        stmts = list(body)
        if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
            stmts = stmts[1:]
        if not stmts:
            return True
        if len(stmts) == 1:
            s = stmts[0]
            if isinstance(s, ast.Pass):
                return True
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis:
                return True
            if isinstance(s, ast.Raise) and s.exc is not None:
                exc_str = ast.unparse(s.exc) if hasattr(ast, "unparse") else ""
                if "NotImplementedError" in exc_str:
                    return True
        return False

    def visit(node: ast.AST, in_skip_cls: bool = False) -> None:
        if isinstance(node, ast.ClassDef):
            skip = in_skip_cls or is_skip_class(node)
            for child in node.body:
                visit(child, skip)
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not in_skip_cls and not is_abstract_or_overload(node) and body_is_stub(node.body):
                violations.append({
                    "rule": "R3_ANTI_STUB",
                    "file": rel_path,
                    "line": node.lineno,
                    "message": f"Ham/method '{node.name}' la stub rong (pass / ... / NotImplementedError).",
                })
            return
        for child in ast.iter_child_nodes(node):
            visit(child, in_skip_cls)

    visit(tree)
    return violations


def check_64bit_ids_in_schemas(file_path: Path, rel_path: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    source = file_path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError:
        return violations

    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [ast.unparse(b) for b in node.bases]
        if not any("BaseModel" in b or "Schema" in b or "Response" in b or "Row" in b for b in bases):
            continue
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                field_name = stmt.target.id
                if field_name in ID_64BIT_FIELDS:
                    ann_str = ast.unparse(stmt.annotation)
                    if re.search(r"\bint\b", ann_str) and not re.search(r"\bstr\b", ann_str):
                        violations.append({
                            "rule": "R8_64BIT_ID_STR",
                            "file": rel_path,
                            "line": stmt.lineno,
                            "message": f"Truong 64-bit '{node.name}.{field_name}' khai bao '{ann_str}' — bat buoc kieu 'str'.",
                        })
    return violations


def check_migration_security(mig_path: Path, rel_path: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    text = mig_path.read_text(encoding="utf-8", errors="replace")

    enable_rls = len(re.findall(r"ENABLE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE))
    force_rls = len(re.findall(r"FORCE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE))
    # Also allow programmatic loop if all 24 tenant tables are explicitly listed in a TENANT_TABLES tuple/list
    if enable_rls < 24 or force_rls < 24:
        has_loop = bool(re.search(r"ENABLE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE)) and bool(
            re.search(r"FORCE\s+ROW\s+LEVEL\s+SECURITY", text, re.IGNORECASE)
        )
        tenant_list_match = re.search(r"TENANT_TABLES\s*=\s*[\[\(]([\s\S]*?)[\]\)]", text)
        listed_count = len(re.findall(r"['\"][a-z_]+['\"]", tenant_list_match.group(1))) if tenant_list_match else 0
        if not (has_loop and listed_count >= 24):
            violations.append({
                "rule": "R5_DB_RLS_24",
                "file": rel_path,
                "line": 0,
                "message": f"Khong du 24 bang ENABLE+FORCE RLS (tim thay enable={enable_rls}, force={force_rls}, TENANT_TABLES={listed_count}).",
            })

    sec_def_count = len(re.findall(r"SECURITY\s+DEFINER", text, re.IGNORECASE))
    if sec_def_count < 10:
        violations.append({
            "rule": "R5_DB_SEC_DEFINER_10",
            "file": rel_path,
            "line": 0,
            "message": f"Thieu ham SECURITY DEFINER (tim thay {sec_def_count}/10 theo Design Lock v3).",
        })
    for fn_name in REQUIRED_SEC_DEFINER_FUNCS:
        if fn_name not in text:
            violations.append({
                "rule": "R5_DB_SEC_DEFINER_MISSING",
                "file": rel_path,
                "line": 0,
                "message": f"Thieu ham SECURITY DEFINER bat buoc '{fn_name}'.",
            })

    for token, desc in [
        ("role = 'admin'", "kiem tra role = 'admin' trong ham Admin SECURITY DEFINER"),
        ("failed_attempts", "cot email_tokens.failed_attempts chong brute-force OTP"),
        ("rotated_at", "cot user_sessions.rotated_at cho 5s multi-tab grace"),
        ("device_machine_id", "cot device_machine_id cho Multi-PC media_assets"),
        ("DRYRUN_OK", "trang thai DRYRUN_OK tren publish_jobs.status"),
        ("QUEUED", "trang thai QUEUED tren publish_jobs.status"),
        ("spc_u", "rang buoc UNIQUE(spc_u) chong trung UID"),
    ]:
        if token not in text:
            violations.append({
                "rule": "R5_DB_SCHEMA_V3",
                "file": rel_path,
                "line": 0,
                "message": f"Thieu thanh phan bat buoc trong migration 001: {desc} ('{token}').",
            })
    return violations


def run_audit(repo_root: Path, contract: Path | None, role: str, base_ref: str | None) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    _, head_sha = run_git(repo_root, ["rev-parse", "HEAD"])
    changed_files = get_changed_files(repo_root, base_ref)

    # Rule 1: Owned Paths
    owned_patterns: list[str] = []
    if contract and contract.exists():
        owned_patterns = parse_owned_paths_from_contract(contract)
    if role == "coder":
        for rel in changed_files:
            if rel in PROTECTED_AUDIT_SCRIPTS:
                violations.append({"rule": "R1_PROTECTED_SCRIPT", "file": rel, "line": 0, "message": "Coder bi cam sua script kiem toan."})
            if "/tests/acceptance/" in f"/{rel}" or rel.startswith("tests/e2e/") or rel.startswith("docs/"):
                violations.append({"rule": "R1_FORBIDDEN_AREA", "file": rel, "line": 0, "message": "Coder bi cam sua tests/acceptance, tests/e2e, hoac docs/."})
            if owned_patterns and not match_owned(rel, owned_patterns):
                violations.append({"rule": "R1_OWNED_PATHS", "file": rel, "line": 0, "message": "File nam ngoai Owned Paths trong 01_input_contract.md."})

    # Per-file checks on changed files
    for rel in changed_files:
        fpath = repo_root / rel
        if not fpath.exists() or not fpath.is_file():
            continue
        if rel.startswith("docs/") or rel in PROTECTED_AUDIT_SCRIPTS:
            continue
        suffix = fpath.suffix.lower()
        is_code = suffix in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".yml", ".yaml", ".toml", ".ps1", ".sh", ".bat", ".sql"} or fpath.name == "Dockerfile"
        if not is_code:
            continue

        content = fpath.read_text(encoding="utf-8", errors="replace")

        # Rule 2: Blacklist AGENTS.md
        for bname, bpat in BLACKLIST_PATTERNS:
            for idx, line in enumerate(content.splitlines(), 1):
                if bpat.search(line):
                    violations.append({"rule": f"R2_BLACKLIST_{bname}", "file": rel, "line": idx, "message": f"Phat hien chuoi cam '{bname}'."})

        # Rule 3: Anti-stub & TODO/FIXME
        is_prod_code = (
            rel.startswith("backend/app/")
            or rel.startswith("frontend/src/")
            or (rel.startswith("signer-pool/") and "/tests/" not in f"/{rel}")
            or (rel.startswith("desktop/") and not rel.endswith("_test.go"))
        )
        if is_prod_code:
            if suffix == ".py":
                violations.extend(check_python_stubs_ast(fpath, rel))
            for idx, line in enumerate(content.splitlines(), 1):
                if re.search(r"(?:#|//)\s*(?:TODO|FIXME)\b", line):
                    violations.append({"rule": "R3_TODO_FIXME", "file": rel, "line": idx, "message": "Con comment TODO/FIXME trong ma nguon san pham."})

        # Rule 4: Single API prefix (/api/v3/...)
        if (rel.startswith("backend/app/routers/") or rel.startswith("backend/app/api/")) and suffix == ".py":
            for idx, line in enumerate(content.splitlines(), 1):
                if re.search(r"['\"]/api/v[12]/", line):
                    violations.append({"rule": "R4_LEGACY_API_PREFIX", "file": rel, "line": idx, "message": "Cam route alias /api/v1/ hoac /api/v2/."})

        # Rule 7: Anti-skip in tests
        if "/tests/" in f"/{rel}" or rel.startswith("tests/"):
            for idx, line in enumerate(content.splitlines(), 1):
                if "COR_APPROVED_SKIP:" in line:
                    continue
                for spat in SKIP_PATTERNS:
                    if spat.search(line):
                        violations.append({"rule": "R7_TEST_SKIP", "file": rel, "line": idx, "message": "Phat hien skip/xfail khong co COR_APPROVED_SKIP."})

        # Rule 8: 64-bit ID as str in schemas
        if rel.startswith("backend/app/schemas/") and suffix == ".py":
            violations.extend(check_64bit_ids_in_schemas(fpath, rel))

    # Repo-wide invariant checks (always run when target files exist)
    mig_rel = "backend/migrations/versions/001_initial_v3_schema.py"
    if (repo_root / mig_rel).exists():
        violations.extend(check_migration_security(repo_root / mig_rel, mig_rel))

    mig005_rel = "backend/migrations/versions/005_admin_separation_and_clean_schema.py"
    mig005_path = repo_root / mig005_rel
    if mig005_path.exists():
        m5_txt = mig005_path.read_text(encoding="utf-8", errors="replace")
        for req_tok, msg in (
            ("CREATE TABLE admin_users", "Migration 005 thieu bang admin_users."),
            ("CREATE TABLE admin_audit_logs", "Migration 005 thieu bang admin_audit_logs."),
            ("GRANT SELECT, INSERT ON TABLE admin_audit_logs TO svs_app", "Migration 005 phai khoa append-only cho admin_audit_logs."),
            ("ON DELETE SET NULL (preset_id)", "Migration 005 phai dung PG16 column-scoped composite FK ON DELETE SET NULL (preset_id)."),
        ):
            if req_tok not in m5_txt:
                violations.append({"rule": "R5_MIGRATION_005_SECURITY", "file": mig005_rel, "line": 0, "message": msg})

    # Rule 6: Plain-text cookie, uvloop Windows marker, NO Alpine Python
    shopee_model = repo_root / "backend/app/models/shopee.py"
    if shopee_model.exists():
        txt = shopee_model.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(txt.splitlines(), 1):
            if re.search(r"\bcookie_(?:raw|whitelist)\s*[:=].*(?:Text|String)\b", line):
                violations.append({"rule": "R6_PLAINTEXT_COOKIE", "file": "backend/app/models/shopee.py", "line": idx, "message": "Cam luu cookie_raw/cookie_whitelist dang Text/String tran."})

    pyproject = repo_root / "backend/pyproject.toml"
    if pyproject.exists():
        txt = pyproject.read_text(encoding="utf-8", errors="replace")
        for idx, line in enumerate(txt.splitlines(), 1):
            if "uvloop" in line and "win32" not in line and not line.strip().startswith("#"):
                violations.append({"rule": "R6_UVLOOP_WIN_MARKER", "file": "backend/pyproject.toml", "line": idx, "message": "uvloop bat buoc gan marker `sys_platform != 'win32'`."})

    for df_rel in ("backend/Dockerfile", "signer-pool/Dockerfile"):
        df = repo_root / df_rel
        if df.exists():
            txt = df.read_text(encoding="utf-8", errors="replace")
            if re.search(r"FROM\s+python:.*alpine", txt, re.IGNORECASE):
                violations.append({"rule": "R6_NO_ALPINE_PYTHON", "file": df_rel, "line": 1, "message": "CAM base image python alpine (bat buoc python:3.12-slim-bookworm)."})
            if "slim-bookworm" not in txt:
                violations.append({"rule": "R6_REQUIRE_SLIM_BOOKWORM", "file": df_rel, "line": 1, "message": "Dockerfile Python bat buoc dung base image `python:3.12-slim-bookworm`."})

    # Rule 9: Desktop no Yamux + require fhttp/utls
    go_mod = repo_root / "desktop/go.mod"
    if go_mod.exists():
        txt = go_mod.read_text(encoding="utf-8", errors="replace")
        if "hashicorp/yamux" in txt:
            violations.append({"rule": "R9_NO_YAMUX", "file": "desktop/go.mod", "line": 0, "message": "desktop/go.mod van con hashicorp/yamux."})
        for req_pkg in ("github.com/bogdanfinn/fhttp", "github.com/bogdanfinn/utls"):
            if req_pkg not in txt:
                violations.append({"rule": "R9_MISSING_FHTTP_UTLS", "file": "desktop/go.mod", "line": 0, "message": f"desktop/go.mod thieu {req_pkg}."})

    # Rule 10: CRLF for START_V3_LOCAL.bat
    bat_file = repo_root / "START_V3_LOCAL.bat"
    if bat_file.exists():
        raw_bytes = bat_file.read_bytes()
        if b"\n" in raw_bytes.replace(b"\r\n", b""):
            violations.append({"rule": "R10_BAT_CRLF", "file": "START_V3_LOCAL.bat", "line": 0, "message": "START_V3_LOCAL.bat phai dung chuan line-ending CRLF."})

    return {
        "passed": len(violations) == 0,
        "role": role,
        "repo_root": str(repo_root),
        "base_ref": base_ref or "ALL_TRACKED",
        "head_sha": head_sha,
        "changed_files_count": len(changed_files),
        "changed_files": changed_files,
        "violations_count": len(violations),
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Static AST & Security Audit for Shopee Video Studio V3.")
    parser.add_argument("--repo-root", default=".", help="Thu muc goc Git repo v3")
    parser.add_argument("--contract", default=None, help="Duong dan 01_input_contract.md")
    parser.add_argument("--role", choices=["coder", "r1", "r2"], default="coder")
    parser.add_argument("--base-ref", default="NONE", help="Commit/branch goc de git diff (hoac NONE de quet toan repo)")
    parser.add_argument("--out", default=None, help="Ghi bao cao JSON ra file")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    contract = Path(args.contract).resolve() if args.contract else None
    report = run_audit(repo_root, contract, args.role, args.base_ref)

    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    status = "PASS" if report["passed"] else "FAIL"
    print(f"[static_audit] status={status} role={args.role} files={report['changed_files_count']} violations={report['violations_count']}")
    for v in report["violations"]:
        print(f"  - [{v['rule']}] {v['file']}:{v['line']} -> {v['message']}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
