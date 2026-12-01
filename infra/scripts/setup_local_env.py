"""Local Windows environment bootstrap & service manager for Shopee Video Studio V3.

Owned exclusively by `cor` (Coordinator).
Manages:
1. Clean isolated PostgreSQL 16.9 cluster at `v3/.devdata/pg_v3/` on 127.0.0.1:5432
   (reusing read-only portable binaries from `v2/.devdata/pg/runtime/bin/`, NEVER touching `v2/.devdata/pg/data/`).
   Creates roles `svs_migrator` (OWNER of all 6 V3 databases) and `svs_app` (NOSUPERUSER NOBYPASSRLS),
   plus the 6 isolated V3 databases from docs/08 Section 2.3 and required extensions (`unaccent`, `pgcrypto`, `pg_trgm`).
2. Two isolated local Redis/Memurai instances at `v3/.devdata/redis_v3/`:
   - `redis-queue` on 127.0.0.1:6379 (`maxmemory-policy noeviction`, databases 16)
   - `redis-cache` on 127.0.0.1:6380 (`maxmemory 512mb`, `maxmemory-policy allkeys-lru`, databases 16)

Usage:
    v3/.venv/Scripts/python.exe infra/scripts/setup_local_env.py init-pg
    v3/.venv/Scripts/python.exe infra/scripts/setup_local_env.py start-redis
    v3/.venv/Scripts/python.exe infra/scripts/setup_local_env.py check
    v3/.venv/Scripts/python.exe infra/scripts/setup_local_env.py reset-db svs_v3_qa_r2
    v3/.venv/Scripts/python.exe infra/scripts/setup_local_env.py stop-all
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

V3_ROOT = Path(__file__).resolve().parents[2]
PG_BIN_DIR = Path(
    os.environ.get(
        "SVS_PG_BIN_DIR",
        str(V3_ROOT.parent / "v2" / ".devdata" / "pg" / "runtime" / "bin"),
    )
)
DEVDATA_DIR = V3_ROOT / ".devdata"
PG_ROOT = DEVDATA_DIR / "pg_v3"
PG_DATA = PG_ROOT / "data"
PG_LOG = PG_ROOT / "pg.log"
REDIS_ROOT = DEVDATA_DIR / "redis_v3"

PG_HOST = os.environ.get("SVS_TEST_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("SVS_TEST_PG_PORT", "5432"))
PG_SUPERUSER = os.environ.get("SVS_PG_SUPERUSER", "postgres")
PG_MIGRATOR_USER = os.environ.get("SVS_PG_MIGRATOR_USER", "svs_migrator")
PG_MIGRATOR_PASS = os.environ.get("SVS_PG_MIGRATOR_PASS", "svs_migrator_local_dev")
PG_APP_USER = os.environ.get("SVS_PG_APP_USER", "svs_app")
PG_APP_PASS = os.environ.get("SVS_PG_APP_PASS", "svs_app_local_dev")

REDIS_QUEUE_PORT = int(os.environ.get("SVS_REDIS_QUEUE_PORT", "6379"))
REDIS_CACHE_PORT = int(os.environ.get("SVS_REDIS_CACHE_PORT", "6380"))

V3_DATABASES = [
    "svs_v3_dev",
    "svs_v3_test_becore",
    "svs_v3_test_bedomain",
    "svs_v3_test_signer",
    "svs_v3_qa_r1",
    "svs_v3_qa_r1_be",
    "svs_v3_qa_r1_infra",
    "svs_v3_qa_r2",
]

REQUIRED_EXTENSIONS = ("unaccent", "pgcrypto", "pg_trgm")


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_for_port(host: str, port: int, timeout_sec: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if is_port_open(host, port):
            return True
        time.sleep(0.25)
    return False


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd or V3_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n{proc.stdout}")
    return proc


def assert_safe_v3_data_path(target: Path) -> None:
    resolved = target.resolve()
    v3_devdata = DEVDATA_DIR.resolve()
    if not str(resolved).lower().startswith(str(v3_devdata).lower()):
        raise RuntimeError(f"SAFETY ABORT: path {resolved} is outside {v3_devdata}")


def ensure_pg_binaries() -> tuple[Path, Path, Path]:
    initdb = PG_BIN_DIR / "initdb.exe"
    pg_ctl = PG_BIN_DIR / "pg_ctl.exe"
    postgres = PG_BIN_DIR / "postgres.exe"
    for exe in (initdb, pg_ctl, postgres):
        if not exe.is_file():
            raise FileNotFoundError(f"Missing PostgreSQL binary: {exe}")
    return initdb, pg_ctl, postgres


def init_and_start_pg() -> None:
    initdb, pg_ctl, _ = ensure_pg_binaries()
    assert_safe_v3_data_path(PG_DATA)
    PG_ROOT.mkdir(parents=True, exist_ok=True)

    if not (PG_DATA / "PG_VERSION").is_file():
        print(f"[pg] Initializing clean PostgreSQL 16.9 cluster at {PG_DATA}...")
        run_cmd(
            [
                str(initdb),
                "-D",
                str(PG_DATA),
                "-U",
                PG_SUPERUSER,
                "-E",
                "UTF8",
                "--locale=C",
                "-A",
                "trust",
            ]
        )
        conf_path = PG_DATA / "postgresql.conf"
        conf_text = conf_path.read_text(encoding="utf-8", errors="replace")
        override_block = (
            "\n# === Shopee Video Studio V3 Local Dev/QA Overrides ===\n"
            f"listen_addresses = '{PG_HOST}'\n"
            f"port = {PG_PORT}\n"
            "max_connections = 120\n"
            "shared_buffers = 256MB\n"
            "work_mem = 16MB\n"
            "log_timezone = 'Asia/Ho_Chi_Minh'\n"
            "timezone = 'Asia/Ho_Chi_Minh'\n"
        )
        conf_path.write_text(conf_text + override_block, encoding="utf-8")
        hba_path = PG_DATA / "pg_hba.conf"
        hba_lines = [
            "# V3 local isolated cluster HBA (loopback only)",
            "host    all             postgres        127.0.0.1/32            trust",
            "host    all             postgres        ::1/128                 trust",
            "host    all             all             127.0.0.1/32            scram-sha-256",
            "host    all             all             ::1/128                 scram-sha-256",
        ]
        hba_path.write_text("\n".join(hba_lines) + "\n", encoding="utf-8")
    else:
        print(f"[pg] Cluster already initialized at {PG_DATA}")

    status_proc = run_cmd([str(pg_ctl), "-D", str(PG_DATA), "status"], check=False)
    if status_proc.returncode == 0:
        print(f"[pg] PostgreSQL already running on {PG_HOST}:{PG_PORT}")
    else:
        if is_port_open(PG_HOST, PG_PORT):
            raise RuntimeError(f"Port {PG_HOST}:{PG_PORT} is occupied by another process!")
        print(f"[pg] Starting PostgreSQL 16.9 on {PG_HOST}:{PG_PORT}...", flush=True)
        subprocess.run(
            [str(pg_ctl), "-D", str(PG_DATA), "-l", str(PG_LOG), "-w", "start"],
            cwd=str(V3_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            check=True,
        )
        if not wait_for_port(PG_HOST, PG_PORT, timeout_sec=20.0):
            raise RuntimeError(f"PostgreSQL failed to open {PG_HOST}:{PG_PORT}")
        print(f"[pg] Started successfully on {PG_HOST}:{PG_PORT}", flush=True)

    provision_roles_and_databases()


def provision_roles_and_databases() -> None:
    import psycopg
    from psycopg import sql

    with psycopg.connect(
        host=PG_HOST,
        port=PG_PORT,
        user=PG_SUPERUSER,
        dbname="postgres",
        autocommit=True,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (PG_MIGRATOR_USER,))
            if cur.fetchone() is None:
                cur.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE"
                    ).format(sql.Identifier(PG_MIGRATOR_USER), sql.Literal(PG_MIGRATOR_PASS))
                )
            else:
                cur.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER").format(
                        sql.Identifier(PG_MIGRATOR_USER), sql.Literal(PG_MIGRATOR_PASS)
                    )
                )

            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (PG_APP_USER,))
            if cur.fetchone() is None:
                cur.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
                    ).format(sql.Identifier(PG_APP_USER), sql.Literal(PG_APP_PASS))
                )
            else:
                cur.execute(
                    sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                        sql.Identifier(PG_APP_USER), sql.Literal(PG_APP_PASS)
                    )
                )

            for db_name in V3_DATABASES:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
                if cur.fetchone() is None:
                    cur.execute(
                        sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8'").format(
                            sql.Identifier(db_name), sql.Identifier(PG_MIGRATOR_USER)
                        )
                    )
                else:
                    cur.execute(
                        sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
                            sql.Identifier(db_name), sql.Identifier(PG_MIGRATOR_USER)
                        )
                    )
                cur.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                        sql.Identifier(db_name), sql.Identifier(PG_APP_USER)
                    )
                )

    for db_name in V3_DATABASES:
        bootstrap_single_db(db_name)

    print(f"[pg] Provisioned roles ({PG_MIGRATOR_USER}, {PG_APP_USER}) and {len(V3_DATABASES)} V3 databases.")


def bootstrap_single_db(db_name: str) -> None:
    import psycopg
    from psycopg import sql

    with psycopg.connect(
        host=PG_HOST,
        port=PG_PORT,
        user=PG_SUPERUSER,
        dbname=db_name,
        autocommit=True,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(PG_MIGRATOR_USER))
            )
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(PG_APP_USER))
            )
            cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cur.execute(
                sql.SQL("GRANT CREATE ON SCHEMA public TO {}").format(sql.Identifier(PG_MIGRATOR_USER))
            )
            for ext in REQUIRED_EXTENSIONS:
                cur.execute(sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(ext)))


def reset_database(db_name: str) -> None:
    if db_name not in V3_DATABASES:
        raise ValueError(f"Refusing to reset non-V3 database: {db_name}. Allowed: {V3_DATABASES}")
    import psycopg
    from psycopg import sql

    with psycopg.connect(
        host=PG_HOST,
        port=PG_PORT,
        user=PG_SUPERUSER,
        dbname="postgres",
        autocommit=True,
    ) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (db_name,),
            )
            cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
            cur.execute(
                sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8'").format(
                    sql.Identifier(db_name), sql.Identifier(PG_MIGRATOR_USER)
                )
            )
            cur.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(db_name), sql.Identifier(PG_APP_USER)
                )
            )
    bootstrap_single_db(db_name)
    print(f"[pg] Reset clean database '{db_name}' (owner={PG_MIGRATOR_USER}, extensions={REQUIRED_EXTENSIONS}).")


def find_redis_server_exe() -> Path:
    candidates = [
        DEVDATA_DIR / "memurai_bin" / "Memurai" / "memurai.exe",
        Path(r"C:\Program Files\Memurai\memurai.exe"),
        Path(r"C:\Program Files (x86)\Memurai\memurai.exe"),
    ]
    for name in ("memurai", "memurai.exe", "redis-server", "redis-server.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(
        "Memurai/Redis executable not found. Extract Memurai Developer MSI into v3/.devdata/memurai_bin/ or install Memurai."
    )


def write_redis_configs() -> tuple[Path, Path]:
    assert_safe_v3_data_path(REDIS_ROOT)
    q_dir = REDIS_ROOT / "queue_data"
    c_dir = REDIS_ROOT / "cache_data"
    q_dir.mkdir(parents=True, exist_ok=True)
    c_dir.mkdir(parents=True, exist_ok=True)

    q_conf = REDIS_ROOT / "redis-queue.conf"
    q_conf.write_text(
        "\n".join(
            [
                "bind 127.0.0.1",
                f"port {REDIS_QUEUE_PORT}",
                "databases 16",
                "appendonly yes",
                "maxmemory 256mb",
                "maxmemory-policy noeviction",
                f'dir "{q_dir.as_posix()}"',
                f'logfile "{(REDIS_ROOT / "redis-queue.log").as_posix()}"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    c_conf = REDIS_ROOT / "redis-cache.conf"
    c_conf.write_text(
        "\n".join(
            [
                "bind 127.0.0.1",
                f"port {REDIS_CACHE_PORT}",
                "databases 16",
                'save ""',
                "appendonly no",
                "maxmemory 512mb",
                "maxmemory-policy allkeys-lru",
                f'dir "{c_dir.as_posix()}"',
                f'logfile "{(REDIS_ROOT / "redis-cache.log").as_posix()}"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return q_conf, c_conf


def start_redis_instances() -> None:
    exe = find_redis_server_exe()
    q_conf, c_conf = write_redis_configs()
    creation_flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

    for label, port, conf in (
        ("redis-queue", REDIS_QUEUE_PORT, q_conf),
        ("redis-cache", REDIS_CACHE_PORT, c_conf),
    ):
        if is_port_open("127.0.0.1", port):
            print(f"[redis] {label} already listening on 127.0.0.1:{port}")
            continue
        print(f"[redis] Starting {label} on 127.0.0.1:{port} using {exe.name}...")
        proc = subprocess.Popen(
            [str(exe), str(conf)],
            cwd=str(REDIS_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creation_flags,
        )
        pid_file = REDIS_ROOT / f"{label}.pid"
        pid_file.write_text(str(proc.pid), encoding="utf-8")
        if not wait_for_port("127.0.0.1", port, timeout_sec=15.0):
            raise RuntimeError(f"{label} failed to open port 127.0.0.1:{port}")
        print(f"[redis] {label} listening on 127.0.0.1:{port} (pid={proc.pid})")


def stop_all() -> None:
    try:
        _, pg_ctl, _ = ensure_pg_binaries()
        if (PG_DATA / "PG_VERSION").is_file():
            run_cmd([str(pg_ctl), "-D", str(PG_DATA), "-m", "fast", "stop"], check=False)
            print("[pg] Stopped V3 PostgreSQL cluster.")
    except Exception as exc:
        print(f"[pg] Stop warning: {exc}")

    import redis

    for label, port in (("redis-queue", REDIS_QUEUE_PORT), ("redis-cache", REDIS_CACHE_PORT)):
        if is_port_open("127.0.0.1", port):
            try:
                client = redis.Redis(host="127.0.0.1", port=port, socket_timeout=2)
                client.shutdown(nosave=False)
                print(f"[redis] Shut down {label} on :{port}")
            except Exception as exc:
                print(f"[redis] Shutdown notice for {label}: {exc}")


def check_all() -> int:
    import psycopg
    import redis

    ok = True
    print("=== V3 Local Environment Health Check ===")

    try:
        with psycopg.connect(
            host=PG_HOST,
            port=PG_PORT,
            user=PG_SUPERUSER,
            dbname="postgres",
            connect_timeout=3,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT version()")
                ver = cur.fetchone()[0]
                print(f"[OK] PostgreSQL: {ver}")
                cur.execute(
                    "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN (%s, %s) ORDER BY rolname",
                    (PG_APP_USER, PG_MIGRATOR_USER),
                )
                roles = cur.fetchall()
                for rolname, rolsuper, rolbypassrls in roles:
                    print(f"  role={rolname} rolsuper={rolsuper} rolbypassrls={rolbypassrls}")
                    if rolname == PG_APP_USER and (rolsuper or rolbypassrls):
                        print(f"[FAIL] {PG_APP_USER} MUST be NOSUPERUSER NOBYPASSRLS!")
                        ok = False

                cur.execute(
                    """
                    SELECT d.datname, pg_get_userbyid(d.datdba)
                    FROM pg_database d
                    WHERE d.datname = ANY(%s)
                    ORDER BY d.datname
                    """,
                    (V3_DATABASES,),
                )
                found_dbs = dict(cur.fetchall())
                for db in V3_DATABASES:
                    owner = found_dbs.get(db)
                    if owner != PG_MIGRATOR_USER:
                        print(f"[FAIL] DB {db}: owner={owner!r} (expected {PG_MIGRATOR_USER!r})")
                        ok = False
                    else:
                        print(f"  [OK] DB {db} (owner={owner})")

        # Verify login works for svs_migrator and svs_app on svs_v3_dev
        for u, pw in ((PG_MIGRATOR_USER, PG_MIGRATOR_PASS), (PG_APP_USER, PG_APP_PASS)):
            with psycopg.connect(
                host=PG_HOST, port=PG_PORT, user=u, password=pw, dbname="svs_v3_dev"
            ) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT current_user, current_database()")
                    cu, cd = cur.fetchone()
                    print(f"  [OK] Login verified: user={cu} db={cd}")
    except Exception as exc:
        print(f"[FAIL] PostgreSQL check failed: {exc}")
        ok = False

    for label, port, expected_policy in (
        ("redis-queue", REDIS_QUEUE_PORT, "noeviction"),
        ("redis-cache", REDIS_CACHE_PORT, "allkeys-lru"),
    ):
        try:
            client = redis.Redis(host="127.0.0.1", port=port, socket_timeout=3, decode_responses=True)
            pong = client.ping()
            policy = client.config_get("maxmemory-policy").get("maxmemory-policy", "")
            info = client.info("server")
            ver = info.get("redis_version", "unknown")
            if pong and policy == expected_policy:
                print(f"[OK] {label} (:{port}): PONG, redis_version={ver}, maxmemory-policy={policy}")
            else:
                print(
                    f"[FAIL] {label} (:{port}): pong={pong}, policy={policy!r} (expected {expected_policy!r})"
                )
                ok = False
        except Exception as exc:
            print(f"[FAIL] {label} (:{port}) check failed: {exc}")
            ok = False

    return 0 if ok else 1


def serve_daemons() -> int:
    """Start PG 16.9 + 2 Memurai Redis instances and keep supervising them as a foreground daemon."""
    init_and_start_pg()
    start_redis_instances()
    rc = check_all()
    if rc != 0:
        return rc
    print("[daemon] V3 PostgreSQL 16.9 (:5432) + redis-queue (:6379) + redis-cache (:6380) READY and supervised.", flush=True)
    try:
        while True:
            time.sleep(15)
            if not is_port_open(PG_HOST, PG_PORT):
                print("[daemon] WARN: PostgreSQL port closed, restarting...", flush=True)
                init_and_start_pg()
            if not is_port_open("127.0.0.1", REDIS_QUEUE_PORT) or not is_port_open("127.0.0.1", REDIS_CACHE_PORT):
                print("[daemon] WARN: Redis port closed, restarting...", flush=True)
                start_redis_instances()
    except KeyboardInterrupt:
        stop_all()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap & manage V3 local Windows PG16 + 2 Redis.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-pg", help="Initialize & start clean V3 PG16.9 cluster + roles + 6 DBs")
    sub.add_parser("start-redis", help="Write configs & start 2 isolated Memurai/Redis instances")
    sub.add_parser("start-all", help="Start PG16 + 2 Redis instances")
    sub.add_parser("serve-daemons", help="Start and supervise PG16 + 2 Redis as a long-running daemon")
    sub.add_parser("stop-all", help="Stop PG16 + 2 Redis instances")
    sub.add_parser("check", help="Verify PG16 roles/DBs + 2 Redis instances")
    reset_p = sub.add_parser("reset-db", help="Drop & recreate a clean V3 database owned by svs_migrator")
    reset_p.add_argument("dbname", choices=V3_DATABASES)
    args = parser.parse_args(argv)

    if args.cmd == "init-pg":
        init_and_start_pg()
        return 0
    if args.cmd == "start-redis":
        start_redis_instances()
        return 0
    if args.cmd == "start-all":
        init_and_start_pg()
        start_redis_instances()
        return check_all()
    if args.cmd == "serve-daemons":
        return serve_daemons()
    if args.cmd == "stop-all":
        stop_all()
        return 0
    if args.cmd == "reset-db":
        reset_database(args.dbname)
        return 0
    if args.cmd == "check":
        return check_all()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
