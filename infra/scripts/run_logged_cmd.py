"""Wrapper thuc thi lenh kiem thu chuan cho he thong Multi-Agent V3.

Chuc nang:
1. Chay subprocess that, ghi nhan return_code, started_at, finished_at va git HEAD SHA that.
2. Tu dong ap dung Secret Redaction Filter truoc khi luu log ra o dia.
3. Tinh SHA-256 cho file log va cac file bao cao (JUnit XML / Vitest JSON / Go JSON / Playwright JSON).
4. Cap nhat nguyen tu `manifest.json` (hoac manifest tuy chon) trong thu muc attempt.

Cach chay:
    python infra/scripts/run_logged_cmd.py --attempt-dir .qa_evidence/phase_1/P1_T1/attempt_1 ^
        --repo-root . --log-subdir 04_raw_evidence --name pytest_unit ^
        --artifact .qa_evidence/phase_1/P1_T1/attempt_1/04_raw_evidence/pytest_unit.xml ^
        -- pytest backend/tests/unit --junitxml=.qa_evidence/phase_1/P1_T1/attempt_1/04_raw_evidence/pytest_unit.xml
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable


REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(SPC_ST\s*=\s*)([^;\s\"'&]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(SPC_EC\s*=\s*)([^;\s\"'&]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(svs_refresh\s*=\s*)([^;\s\"'&]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Authorization\s*:\s*Bearer\s+)([A-Za-z0-9\-_\.]{16,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Bearer\s+)(eyJ[A-Za-z0-9\-_\.]{16,})"), r"\1[REDACTED]"),
    (re.compile(r"((?:SVS_MASTER_KEY|SIGNER_POOL_SECRET|X-Internal-Secret|X-Local-Token|JWT_SECRET|SMTP_PASSWORD|POSTGRES_PASSWORD)\s*[:=]\s*[\"']?)([^\s\"',;\}]{6,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(af-ac-enc-dat\s*[:=]\s*[\"']?)([A-Za-z0-9+/=_\-]{40,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(cookie_(?:raw|whitelist)_enc\s*[:=]\s*[\"']?)([A-Za-z0-9+/=\\x]{24,})", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:postgresql(?:\+\w+)?|redis|rediss|http|https|socks5h?)://[^:\s/@\"']+:)([^@\s\"']+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
]


def redact_secrets(text: str) -> str:
    result = text
    for pattern, repl in REDACTION_PATTERNS:
        result = pattern.sub(repl, result)
    return result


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
    if proc.returncode == 0:
        return proc.stdout.strip()
    return "UNKNOWN"


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def normalize_rel(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    if "--" not in argv:
        raise SystemExit("ERROR: Thieu dau '--' ngan cach tham so wrapper va lenh can chay.")
    sep_idx = argv.index("--")
    wrapper_args = argv[:sep_idx]
    cmd = argv[sep_idx + 1 :]
    if not cmd:
        raise SystemExit("ERROR: Khong co lenh nao sau dau '--'.")

    parser = argparse.ArgumentParser(description="Run command with redacted logging & SHA-256 manifest.")
    parser.add_argument("--attempt-dir", required=True, help="Thu muc attempt_K trong v3/.qa_evidence/")
    parser.add_argument("--name", required=True, help="Ten buoc (vd: static_audit, pytest_unit, tsc)")
    parser.add_argument("--repo-root", default=".", help="Thu muc goc Git repo v3")
    parser.add_argument("--cwd", default=None, help="Thu muc lam viec khi chay lenh (mac dinh: repo-root)")
    parser.add_argument("--log-subdir", default="04_raw_evidence", help="Thu muc con luu raw log")
    parser.add_argument("--manifest", default="manifest.json", help="Ten file manifest JSON trong attempt-dir")
    parser.add_argument("--artifact", action="append", default=[], help="Duong dan file report (JUnit XML/JSON) can redact + hash")
    return parser.parse_args(wrapper_args), cmd


def redact_text_file_in_place(path: Path) -> None:
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".zip", ".gz"}:
        return
    if not path.exists() or not path.is_file():
        return
    raw = path.read_text(encoding="utf-8", errors="replace")
    redacted = redact_secrets(raw)
    if redacted != raw:
        path.write_text(redacted, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args, cmd = parse_args(sys.argv[1:] if argv is None else argv)
    attempt_dir = Path(args.attempt_dir).resolve()
    repo_root = Path(args.repo_root).resolve()
    run_cwd = Path(args.cwd).resolve() if args.cwd else repo_root
    log_dir = attempt_dir / args.log_subdir
    log_dir.mkdir(parents=True, exist_ok=True)

    started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    proc = subprocess.run(
        cmd,
        cwd=str(run_cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    finished_at = dt.datetime.now(dt.timezone.utc).isoformat()

    safe_output = redact_secrets(proc.stdout or "")
    if safe_output and not safe_output.endswith("\n"):
        safe_output += "\n"
    safe_output += f"EXIT_CODE={proc.returncode}\n"

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", args.name)
    log_path = log_dir / f"{safe_name}.log"
    log_path.write_text(safe_output, encoding="utf-8")

    head_sha = get_git_head(repo_root)
    log_rel = normalize_rel(log_path, attempt_dir)
    log_hash = sha256_file(log_path)

    artifact_hashes: dict[str, str] = {}
    for art_str in args.artifact:
        art_path = Path(art_str)
        if not art_path.is_absolute():
            art_path = (run_cwd / art_path).resolve()
        if art_path.exists() and art_path.is_file():
            redact_text_file_in_place(art_path)
            rel = normalize_rel(art_path, attempt_dir)
            artifact_hashes[rel] = sha256_file(art_path)

    manifest_path = attempt_dir / args.manifest
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {}

    manifest.setdefault("target_commit_sha", head_sha)
    manifest["target_commit_sha"] = head_sha
    manifest["updated_at"] = finished_at
    commands = manifest.setdefault("commands", {})
    commands[args.name] = {
        "command": cmd,
        "cwd": str(run_cwd),
        "return_code": proc.returncode,
        "started_at": started_at,
        "finished_at": finished_at,
        "git_head_sha": head_sha,
        "log_file": log_rel,
        "log_sha256": log_hash,
        "artifacts": artifact_hashes,
    }
    file_hashes = manifest.setdefault("file_hashes", {})
    file_hashes[log_rel] = log_hash
    for rel, digest in artifact_hashes.items():
        file_hashes[rel] = digest

    atomic_write_json(manifest_path, manifest)

    sys.stdout.write(
        f"[run_logged_cmd] name={args.name} return_code={proc.returncode} "
        f"head={head_sha[:12]} log={log_rel} sha256={log_hash[:12]}\n"
    )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
