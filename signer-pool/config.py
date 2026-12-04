"""Environment-driven configuration for Shopee Video Studio V3 Signer Pool.

All native asset/rootfs/profile paths are 100% env-driven with standard
`/opt/svs/native/*` fallbacks (zero hardcoded external host paths).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

POOL_DIR = Path(__file__).resolve().parent

DEFAULT_ROOTFS_PATH = "/opt/svs/native/arm64_rootfs"
DEFAULT_PROFILES_DIR = "/opt/svs/native/profiles"
DEFAULT_SIGNER_SRC_DIR = "/opt/svs/native/signer_src"
DEFAULT_S22_ASSETS_DIR = "/opt/svs/native/s22_assets"

MAX_AUTH_FAILURES_PER_CONN = 5
MAX_URL_LEN = 8192
MAX_BODY_BYTES = 8 * 1024 * 1024
STREAM_READER_LIMIT_BYTES = 16 * 1024 * 1024
REQUIRED_B1_LEN = 76


def configure_utf8_stdio() -> None:
    """Force UTF-8 stdio in both parent and Windows-spawned worker processes."""
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _env_path(env_key: str, default: str) -> str:
    val = (os.getenv(env_key) or "").strip()
    return val or default


def resolve_assets_dir(assets_dir: str | Path | None = None) -> Path:
    """Resolve S22 native assets directory strictly from arg/env/repo-local/standard path."""
    if assets_dir:
        return Path(assets_dir)
    env_dir = (os.getenv("SVS_S22_ASSETS_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    local_assets = POOL_DIR / "assets"
    if local_assets.is_dir():
        return local_assets
    return Path(DEFAULT_S22_ASSETS_DIR)


@dataclass(frozen=True)
class SignerConfig:
    signer_workers: int
    provision_workers: int
    max_tcp_conns: int
    signer_host: str
    signer_port: int
    signer_secret: str
    rootfs_path: str
    profiles_dir: str
    signer_src_dir: str
    assets_dir: Path
    max_signs_per_worker: int
    max_provisions_per_worker: int
    worker_timeout_sec: float
    provision_timeout_sec: float
    idle_conn_timeout_sec: float

    @property
    def s22_live_so(self) -> str:
        return str(self.assets_dir / "libshpssdk_s22_live.so")

    @property
    def s22_z_bin_path(self) -> str:
        return str(self.assets_dir / "s22_z.bin")

    @property
    def s22_cmd_map_path(self) -> str:
        return str(self.assets_dir / "s22_full_cmd_map.json")


def load_config() -> SignerConfig:
    """Load signer-pool settings from environment variables."""
    default_host = "127.0.0.1" if os.name == "nt" else "0.0.0.0"
    signer_host = (
        os.getenv("SVS_SIGNER_HOST")
        or os.getenv("SIGNER_POOL_HOST")
        or default_host
    ).strip() or default_host
    signer_port = int(os.getenv("SVS_SIGNER_PORT") or os.getenv("SIGNER_POOL_PORT") or "9091")
    signer_secret = (os.getenv("SIGNER_POOL_SECRET") or os.getenv("SVS_SIGNER_SECRET") or "").strip()

    return SignerConfig(
        signer_workers=max(1, int(os.getenv("SVS_SIGNER_WORKERS", "2"))),
        provision_workers=max(1, min(2, int(os.getenv("SVS_PROVISION_WORKERS", "1")))),
        max_tcp_conns=max(1, int(os.getenv("SVS_MAX_TCP_CONNS", "128"))),
        signer_host=signer_host,
        signer_port=signer_port,
        signer_secret=signer_secret,
        rootfs_path=_env_path("SVS_ROOTFS_PATH", DEFAULT_ROOTFS_PATH),
        profiles_dir=_env_path("SVS_PROFILES_DIR", DEFAULT_PROFILES_DIR),
        signer_src_dir=_env_path("SVS_SIGNER_SRC_DIR", DEFAULT_SIGNER_SRC_DIR),
        assets_dir=resolve_assets_dir(),
        max_signs_per_worker=max(1, int(os.getenv("SVS_MAX_SIGNS_PER_WORKER", "100"))),
        max_provisions_per_worker=max(1, int(os.getenv("SVS_MAX_PROVISIONS_PER_WORKER", "4"))),
        worker_timeout_sec=float(os.getenv("SVS_SIGNER_TIMEOUT_SEC", "25.0")),
        provision_timeout_sec=float(os.getenv("SVS_PROVISION_TIMEOUT_SEC", "90.0")),
        idle_conn_timeout_sec=float(os.getenv("SVS_IDLE_CONN_TIMEOUT_SEC", "65.0")),
    )


_CFG = load_config()

SIGNER_WORKERS = _CFG.signer_workers
PROVISION_WORKERS = _CFG.provision_workers
MAX_TCP_CONNS = _CFG.max_tcp_conns
SIGNER_HOST = _CFG.signer_host
SIGNER_PORT = _CFG.signer_port
SIGNER_SECRET = _CFG.signer_secret
ROOTFS_PATH = _CFG.rootfs_path
PROFILES_DIR = _CFG.profiles_dir
SIGNER_SRC_DIR = _CFG.signer_src_dir
ASSETS_DIR = _CFG.assets_dir
S22_LIVE_SO = _CFG.s22_live_so
S22_Z_BIN_PATH = _CFG.s22_z_bin_path
S22_CMD_MAP_PATH = _CFG.s22_cmd_map_path
MAX_SIGNS_PER_WORKER = _CFG.max_signs_per_worker
MAX_PROVISIONS_PER_WORKER = _CFG.max_provisions_per_worker
WORKER_TIMEOUT_SEC = _CFG.worker_timeout_sec
PROVISION_TIMEOUT_SEC = _CFG.provision_timeout_sec
IDLE_CONN_TIMEOUT_SEC = _CFG.idle_conn_timeout_sec
