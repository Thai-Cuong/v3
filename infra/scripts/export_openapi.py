"""Xuat FastAPI OpenAPI JSON offline (khong can bat live server uvicorn tranh port).

Cach chay:
    python infra/scripts/export_openapi.py --out .qa_evidence/openapi_latest.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export FastAPI OpenAPI schema offline.")
    parser.add_argument("--repo-root", default=".", help="Thu muc goc Git repo v3")
    parser.add_argument("--out", default=".qa_evidence/openapi_latest.json", help="Duong dan file JSON dau ra")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    backend_dir = repo_root / "backend"
    if not (backend_dir / "app" / "main.py").is_file():
        print(f"[export_openapi] ERROR: Chua tim thay {backend_dir / 'app' / 'main.py'}", file=sys.stderr)
        return 1

    # Dat gia tri moi truong mac dinh an toan cho buoc import schema offline (khong ket noi DB/Redis that)
    os.environ.setdefault("APP_ENV", "local")
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://svs_app:offline@127.0.0.1:5432/svs_v3_dev")
    os.environ.setdefault("REDIS_QUEUE_URL", "redis://127.0.0.1:6379/0")
    os.environ.setdefault("REDIS_CACHE_URL", "redis://127.0.0.1:6380/0")
    os.environ.setdefault("SVS_MASTER_KEY", "0" * 64)
    os.environ.setdefault("JWT_SECRET", "offline-openapi-export-placeholder-secret-key")
    os.environ.setdefault("INTERNAL_SECRET", "offline-internal-secret-placeholder")
    os.environ.setdefault("SIGNER_POOL_SECRET", "offline-signer-secret-placeholder")

    sys.path.insert(0, str(backend_dir))
    from app.main import app  # noqa: PLC0415

    schema = app.openapi()
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (repo_root / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    out_path.write_text(rendered, encoding="utf-8")

    digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    paths_count = len(schema.get("paths", {}))
    print(f"[export_openapi] OK paths={paths_count} out={out_path} sha256={digest[:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
