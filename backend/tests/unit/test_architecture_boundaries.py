"""TC-R2.1: Automated Python AST Architecture Fitness & Boundary Tests for Backend V3.

Enforces hard architectural invariants from docs/13, docs/14 §2, and docs/15 TC-R2.1:
1. Zero imports from `app.api` or `app.routers` inside `app/services/` or `app/core/`.
2. Zero router in `app/api/` importing private (`_...`) helpers from another router in `app/api/`.
3. Zero `.py` files in `backend/app/` exceeding 650 lines (zero exceptions in BE),
   `app/services/studio/auto_prepare.py` strictly < 450 lines, and `backend/app/routers/` deleted.
4. Zero `with_tenant_tx` references/imports/calls inside `app/api/admin/` and `app/services/admin/`.
5. Zero `_try_import_optional_worker_module` dynamic swallowing inside `app/workers/`.
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_APP_DIR = Path(__file__).resolve().parents[2] / "app"
MAX_BACKEND_FILE_LINES = 650


def _iter_py_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _extract_imported_modules(tree: ast.AST) -> list[tuple[str, list[str]]]:
    """Return `(module_name, [imported_names])` for all Import & ImportFrom nodes."""
    out: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append((alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names = [alias.name for alias in node.names]
            out.append((mod, names))
    return out


def test_tc_r2_1_zero_services_or_core_imports_from_api_or_routers() -> None:
    """One-way layering: `app/services/` and `app/core/` must NEVER import from `app.api` or `app.routers`."""
    violations: list[str] = []
    for layer_dir in (BACKEND_APP_DIR / "services", BACKEND_APP_DIR / "core"):
        for py_file in _iter_py_files(layer_dir):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = py_file.relative_to(BACKEND_APP_DIR).as_posix()
            for mod, names in _extract_imported_modules(tree):
                if mod == "app.api" or mod.startswith("app.api.") or mod == "app.routers" or mod.startswith("app.routers."):
                    violations.append(f"{rel} imports forbidden layer '{mod}' ({names})")
                if mod == "app" and any(n in ("api", "routers") for n in names):
                    violations.append(f"{rel} imports forbidden package from app: {names}")
    assert not violations, "Layering violations detected:\n" + "\n".join(violations)


def test_tc_r2_1_zero_cross_router_private_imports() -> None:
    """Routers under `app/api/` must never import private (`_...`) symbols from another router module."""
    violations: list[str] = []
    api_dir = BACKEND_APP_DIR / "api"
    for py_file in _iter_py_files(api_dir):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        rel = py_file.relative_to(BACKEND_APP_DIR).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                is_router_import = mod.startswith("app.api.") or mod.startswith("app.routers.") or node.level > 0
                if is_router_import:
                    private_names = [a.name for a in node.names if a.name.startswith("_")]
                    if private_names:
                        violations.append(f"{rel} imports private symbols {private_names} from '{mod or '.'}'")
    assert not violations, "Cross-router private import violations:\n" + "\n".join(violations)


def test_tc_r2_1_backend_file_size_ceiling_650_and_routers_deleted() -> None:
    """0 files in `backend/app/` > 650 lines, `auto_prepare.py` < 450 lines, and `app/routers/` removed."""
    assert not (BACKEND_APP_DIR / "routers").exists(), "Legacy backend/app/routers/ directory must be completely removed."

    oversized: list[str] = []
    for py_file in _iter_py_files(BACKEND_APP_DIR):
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        if line_count > MAX_BACKEND_FILE_LINES:
            rel = py_file.relative_to(BACKEND_APP_DIR).as_posix()
            oversized.append(f"{rel}: {line_count} lines (> {MAX_BACKEND_FILE_LINES})")
    assert not oversized, "Backend files exceeding 650-line hard ceiling:\n" + "\n".join(oversized)

    auto_prepare_path = BACKEND_APP_DIR / "services" / "studio" / "auto_prepare.py"
    assert auto_prepare_path.is_file(), "services/studio/auto_prepare.py missing"
    ap_lines = len(auto_prepare_path.read_text(encoding="utf-8").splitlines())
    assert ap_lines < 450, f"auto_prepare.py is {ap_lines} lines (must be < 450)"


def test_tc_r2_1_zero_with_tenant_tx_in_admin_api_and_services() -> None:
    """Admin plane (`api/admin/` & `services/admin/`) must use SECURITY DEFINER RPCs, never `with_tenant_tx`."""
    violations: list[str] = []
    for admin_dir in (BACKEND_APP_DIR / "api" / "admin", BACKEND_APP_DIR / "services" / "admin"):
        for py_file in _iter_py_files(admin_dir):
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py_file))
            rel = py_file.relative_to(BACKEND_APP_DIR).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "with_tenant_tx":
                    violations.append(f"{rel}:{node.lineno} references with_tenant_tx")
                elif isinstance(node, ast.Attribute) and node.attr == "with_tenant_tx":
                    violations.append(f"{rel}:{node.lineno} accesses attribute with_tenant_tx")
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == "with_tenant_tx":
                            violations.append(f"{rel}:{node.lineno} imports with_tenant_tx")
    assert not violations, "Admin plane with_tenant_tx violations:\n" + "\n".join(violations)


def test_tc_r2_1_no_optional_worker_module_swallowing() -> None:
    """`app/workers/` must use explicit fail-fast imports with zero `_try_import_optional_worker_module`."""
    for py_file in _iter_py_files(BACKEND_APP_DIR / "workers"):
        src = py_file.read_text(encoding="utf-8")
        assert "_try_import_optional_worker_module" not in src, (
            f"Found forbidden dynamic worker swallowing in {py_file.name}"
        )
