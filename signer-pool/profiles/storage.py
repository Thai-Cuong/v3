"""Atomic profile persistence & Stage-A 3-Layer 76B provisioning workflow."""

from __future__ import annotations

import base64
import gc
import json
import logging
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import tls_client

import config

from .identity import generate_multi_model_device_tags, generate_synchronized_identity
from .integrity_hashes import LOCKED_APK_INTEGRITY_HASH_TAGS
from .templates import HARDWARE_TEMPLATES, resolve_hw_key
from .tlv_codec import (
    decode_risk_token_info,
    load_ground_truth_4_frames,
    pack_inner_tlv_buffer,
    pack_tlv_65533,
    parse_inner_tlv_clean,
)

_LOG = logging.getLogger("svs.profiles.storage")


def _ensure_signer_paths(signer_src_dir: str) -> None:
    if str(config.POOL_DIR) not in sys.path:
        sys.path.insert(0, str(config.POOL_DIR))
    for p in (
        signer_src_dir,
        str(Path(signer_src_dir) / "tests"),
        str(Path(signer_src_dir).parent),
    ):
        if p and Path(p).is_dir() and p not in sys.path:
            sys.path.insert(0, p)


def _write_file_flushed(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def write_profile_atomic(
    target_root: Path,
    profile_name: str,
    risk_token: str,
    enc_dat_raw: bytes,
    props: dict[str, Any],
    tags_map: dict[int, str],
) -> Path:
    """Atomically write all 4 3-layer profile artifacts into target_root/profile_name."""
    target_root.mkdir(parents=True, exist_ok=True)
    prof_dir = target_root / profile_name
    tmp_dir = target_root / f".tmp_{profile_name}_{uuid.uuid4().hex[:12]}"
    bak_dir: Path | None = None
    tmp_dir.mkdir(parents=False, exist_ok=False)
    try:
        _write_file_flushed(tmp_dir / "device_token.txt", risk_token.encode("utf-8"))
        _write_file_flushed(tmp_dir / "enc_dat.bin", enc_dat_raw)
        _write_file_flushed(
            tmp_dir / "properties.json",
            json.dumps(props, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        _write_file_flushed(
            tmp_dir / "tags_310.json",
            json.dumps({str(k): v for k, v in sorted(tags_map.items())}, indent=2, ensure_ascii=False).encode("utf-8"),
        )
        if prof_dir.exists():
            bak_dir = target_root / f".bak_{profile_name}_{uuid.uuid4().hex[:12]}"
            os.replace(prof_dir, bak_dir)
        os.replace(tmp_dir, prof_dir)
        if bak_dir is not None:
            shutil.rmtree(bak_dir, ignore_errors=True)
        return prof_dir
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if bak_dir is not None and bak_dir.exists() and not prof_dir.exists():
            try:
                os.replace(bak_dir, prof_dir)
            except OSError:
                pass
        raise


def provision_device_profile(
    profile_name: str,
    seed_id: int,
    hw_key: str = "auto",
    spc_f: str = "",
    out_base_dir: str | Path = "",
) -> dict[str, Any]:
    """Run Stage-A provisioning on Qiling ARM64 and write a 3-Layer 76B profile atomically."""
    t0 = time.perf_counter()
    cfg = config.load_config()
    hw_key = resolve_hw_key(hw_key, seed_id)
    if not Path(cfg.s22_live_so).is_file():
        return {"ok": False, "error": "missing_asset: libshpssdk_s22_live.so"}
    if not Path(cfg.s22_z_bin_path).is_file():
        return {"ok": False, "error": "missing_asset: s22_z.bin"}
    if not Path(cfg.s22_cmd_map_path).is_file():
        return {"ok": False, "error": "missing_asset: s22_full_cmd_map.json"}

    hw = HARDWARE_TEMPLATES[hw_key]
    _ensure_signer_paths(cfg.signer_src_dir)
    from qiling_core import load_s22_native_6500_signer_bundle

    Exp9UnifiedLiveSigner, _, _, S22Native6500QilingSigner = load_s22_native_6500_signer_bundle(
        signer_src_dir=cfg.signer_src_dir,
        assets_dir=cfg.assets_dir,
    )

    with open(cfg.s22_cmd_map_path, encoding="utf-8") as f:
        s22_cmd_map = json.load(f)
    s22_frames = load_ground_truth_4_frames(cfg.s22_z_bin_path)

    # Generate synchronized properties & tag identity ONCE before Stage-A starts.
    identity = generate_synchronized_identity(
        seed_id=seed_id,
        hw_key=hw_key,
        base_tags=s22_frames[2]["tags"],
        spc_f=spc_f,
        profile_name=profile_name,
    )
    props = dict(identity.props)
    spc_f_val = identity.spc_f

    ordered_init_cmds = [
        (65498, ""),
        (65502, spc_f_val),
        (65498, ""),
        (4215, "1001"),
        (4302, "https://df.infra.sz.shopee.vn"),
        (4350, "484669676542"),
        (65498, ""),
        (64, "483"),
        (4262, "0"),
        (4263, ""),
        (4251, "0"),
        (4397, "101001"),
        (4238, "false"),
        (4179, hw["gpu_vendor"]),
        (4180, hw["gpu_renderer"]),
        (4181, hw["gl_version"]),
        (4140, ""),
        (4152, s22_cmd_map["4152"]),
        (63, "4134"),
        (4288, "0"),
        (4243, s22_cmd_map["4243"]),
        (4134, s22_cmd_map["4134"]),
        (4255, s22_cmd_map["4255"]),
        (4173, "false"),
        (4139, "{}"),
        (4341, s22_cmd_map["4341"]),
        (4139, "{}"),
        (63, "4233"),
        (4328, ""),
        (4233, s22_cmd_map["4233"]),
        (4234, s22_cmd_map["4234"]),
        (4287, "0"),
        (63, "4114"),
        (4114, s22_cmd_map["4114"]),
        (4289, "0"),
        (4130, s22_cmd_map["4130"]),
        (4135, ""),
        (4182, s22_cmd_map["4182"]),
        (4286, "0"),
        (63, "4134"),
        (4192, s22_cmd_map["4192"]),
        (4288, "0"),
        (65503, ""),
        (65498, ""),
    ]

    S22Native6500QilingSigner._instance = None
    Exp9UnifiedLiveSigner._instance = None
    signer = S22Native6500QilingSigner(
        so_path=cfg.s22_live_so,
        spc_f=spc_f_val,
        init_props=props,
        init_profile_name=profile_name,
        pre_init_mode="19_tags",
        enable_tag_fixes=True,
        enable_vfs=True,
        preload_prefs={},
        sim_groups={"all"},
        default_profile=profile_name,
    )

    state: dict[str, Any] = {"phase": "init", "hook_error": None}
    signer_ref: list[Any] = [signer]

    def hook_aes_3layer(ql: Any) -> None:
        active_signer = signer_ref[0]
        if active_signer is None:
            return
        ptr = ql.arch.regs.x0
        size = int(ql.arch.regs.x1)
        if size > 15 and ptr > 0x1000:
            try:
                raw = bytes(ql.mem.read(ptr, size))
                if len(raw) >= 2 and raw[0] == 0x78:
                    now_ms = int(time.time() * 1000)
                    if state["phase"] == "65533":
                        raw = pack_tlv_65533(raw, model=hw["model"], brand=hw["brand"])
                    elif state["phase"] in ("65530", "65535_r1", "65535_r2"):
                        parsed_raw = parse_inner_tlv_clean(raw)
                        xor_key = bytes.fromhex(parsed_raw["xor_key_hex"])
                        if state["phase"] == "65530":
                            tmpl = s22_frames[1]
                            tmap = identity.render_tags(tmpl["tags"], now_ms=now_ms, round_idx=1, is_65530=True)
                        elif state["phase"] == "65535_r1":
                            tmpl = s22_frames[2]
                            tmap = identity.render_tags(tmpl["tags"], now_ms=now_ms, round_idx=1, is_65530=False)
                        else:
                            tmpl = s22_frames[3]
                            tmap = identity.render_tags(tmpl["tags"], now_ms=now_ms, round_idx=2, is_65530=False)
                        raw = pack_inner_tlv_buffer(tmpl["tag_order"], tmap, xor_key)
                    new_ptr = active_signer.curr_heap
                    active_signer.curr_heap += (len(raw) + 63) & ~15
                    ql.mem.write(new_ptr, raw)
                    ql.arch.regs.x0 = new_ptr
                    ql.arch.regs.x1 = len(raw)
                    active_signer.last_zlib_buf = raw
            except Exception as exc:
                state["hook_error"] = f"{state['phase']}: {exc}"
                _LOG.error("hook_aes_3layer failed in phase=%s: %s", state["phase"], exc)

    def _check_hook_error() -> None:
        if state.get("hook_error"):
            raise RuntimeError(f"hook_aes_3layer_failed: {state['hook_error']}")

    hook_handle = signer.ql.hook_address(hook_aes_3layer, signer.base_addr + 0x73C3C)

    try:
        signer.set_app_id(1001)
        for op, val in ordered_init_cmds:
            signer.execute_command(op, param_str=val)

        with tls_client.Session(client_identifier="okhttp4_android_13", random_tls_extension_order=True) as sess:
            state["phase"] = "65533"
            obj_65533 = signer.execute_command(65533, "")
            _check_hook_error()
            b64_65533 = base64.b64encode(obj_65533.wvvvuwww).decode("ascii")
            url_cfg = "https://df.infra.sz.shopee.vn/v3/config"
            sig_cfg = signer.sign_request(url_cfg, b64_65533.encode("utf-8"))
            hdr_cfg = {
                "sdkVersion": "6500",
                "os": "android",
                "osver": hw["os_release"],
                "model": hw["model"],
                "brand": hw["brand"],
                "Content-Type": "text/plain",
                "shopee-traceid": str(uuid.uuid4()),
                "appId": "1001",
            }
            for k, v in sig_cfg.items():
                if k not in ("af-ac-enc-dat", "af-ac-enc-sz-token", "sfid", "x-sap-sec"):
                    hdr_cfg[k] = v
            r_cfg = sess.post(url_cfg, data=b64_65533, headers=hdr_cfg, timeout_seconds=30)
            if r_cfg.status_code != 200:
                return {"ok": False, "error": f"/v3/config failed: HTTP {r_cfg.status_code}"}
            try:
                cfg_json = r_cfg.json()
            except Exception as exc:
                return {"ok": False, "error": f"/v3/config invalid_json: {exc}"}
            cfg_data = (cfg_json or {}).get("data", "")

            signer.execute_command(4341, s22_cmd_map["4341"])
            signer.execute_command(4219, "188")
            state["phase"] = "65530"
            signer.execute_command(65530, '{"token":""}')
            _check_hook_error()
            signer.execute_command(65481, "")
            signer.execute_command(65477, "")

            obj_65532 = signer.execute_command(65532, cfg_data)
            if obj_65532.wvvvuwwu:
                signer.shared_prefs_store["kcldcfg"] = obj_65532.wvvvuwwu
                signer.shared_prefs_store["32f5e6effd5c827c046906d02b1f57f3"] = obj_65532.wvvvuwwu

            signer.last_zlib_buf = b""
            state["phase"] = "65535_r1"
            obj_65535_r1 = signer.execute_command(65535, '{"token":""}')
            _check_hook_error()
            r1_zlib = signer.last_zlib_buf
            r1_enc_dat_raw = bytes(obj_65535_r1.wvvvuwww or b"")
            r1_b64 = base64.b64encode(r1_enc_dat_raw).decode("ascii")
            r1_tlv = parse_inner_tlv_clean(r1_zlib)

            url_rep = "https://df.infra.sz.shopee.vn/v3/shpsec/report"
            sig_rep = signer.sign_request(url_rep, r1_b64.encode("utf-8"))
            hdr_rep = {
                "sdkVersion": "6500",
                "os": "android",
                "osver": hw["sdk_int"],
                "model": hw["model"],
                "brand": hw["brand"],
                "Content-Type": "text/plain",
                "shopee-traceid": str(uuid.uuid4()),
                "appId": "1001",
                "postType": "1",
                "szdet": str(int(time.time() * 1000)),
            }
            for k, v in sig_rep.items():
                if k not in ("af-ac-enc-dat", "af-ac-enc-sz-token", "sfid", "x-sap-sec"):
                    hdr_rep[k] = v

            r_rep = sess.post(url_rep, data=r1_b64, headers=hdr_rep, timeout_seconds=30)
            if r_rep.status_code != 200:
                return {"ok": False, "error": f"/v3/shpsec/report failed: HTTP {r_rep.status_code}"}
            try:
                resp_json = r_rep.json()
            except Exception as exc:
                return {"ok": False, "error": f"/v3/shpsec/report invalid_json: {exc}"}

        risk_token = ((resp_json or {}).get("data") or {}).get("riskToken", "")
        rt_info = decode_risk_token_info(risk_token)
        if not risk_token or not rt_info.get("valid"):
            return {"ok": False, "error": f"/v3/shpsec/report failed: HTTP {r_rep.status_code}"}
        if rt_info.get("b1_len") != 76:
            return {"ok": False, "error": f"profile_not_3layer_76b: b1_len={rt_info.get('b1_len')}"}

        signer.device_token = risk_token
        signer.execute_command(4095, risk_token)
        signer.execute_command(58, f"{risk_token}&{int(time.time() * 1000)}")
        signer.last_zlib_buf = b""
        state["phase"] = "65535_r2"
        obj_65535_r2 = signer.execute_command(65535, '{"token":""}')
        _check_hook_error()
        r2_enc_dat_raw = bytes(obj_65535_r2.wvvvuwww or b"")
    finally:
        try:
            if hook_handle is not None and signer_ref[0] is not None:
                signer_ref[0].ql.hook_del(hook_handle)
        except Exception:
            pass
        signer_ref[0] = None
        S22Native6500QilingSigner._instance = None
        Exp9UnifiedLiveSigner._instance = None
        gc.collect()

    props["b1_len"] = rt_info["b1_len"]
    props["risk_token_len"] = rt_info["risk_token_len"]

    target_root = Path(out_base_dir) if out_base_dir else (config.POOL_DIR / "generated_profiles")
    write_profile_atomic(
        target_root=target_root,
        profile_name=profile_name,
        risk_token=risk_token,
        enc_dat_raw=r2_enc_dat_raw,
        props=props,
        tags_map=r1_tlv["tags"],
    )

    elapsed_sec = round(time.perf_counter() - t0, 2)
    return {
        "ok": True,
        "profile_name": profile_name,
        "seed_id": seed_id,
        "hw_template": hw_key,
        "brand": hw["brand"],
        "model": hw["model"],
        "sdk": hw["sdk_int"],
        "android_id": props["android_id"],
        "b1_len": rt_info["b1_len"],
        "is_3layer_76b": rt_info["b1_len"] == 76,
        "search_ready": rt_info["b1_len"] == 76,
        "risk_token_len": rt_info["risk_token_len"],
        "enc_dat_bytes": len(r2_enc_dat_raw),
        "total_tags": len(r1_tlv["tags"]),
        "elapsed_sec": elapsed_sec,
    }


def run_self_test() -> dict[str, Any]:
    cfg = config.load_config()
    assert Path(cfg.s22_live_so).is_file(), f"missing {cfg.s22_live_so}"
    assert Path(cfg.s22_z_bin_path).is_file(), f"missing {cfg.s22_z_bin_path}"
    assert Path(cfg.s22_cmd_map_path).is_file(), f"missing {cfg.s22_cmd_map_path}"
    frames = load_ground_truth_4_frames(cfg.s22_z_bin_path)
    r1 = frames[2]
    checked = []
    for idx, hw_key in enumerate(HARDWARE_TEMPLATES.keys(), start=1):
        tmap = generate_multi_model_device_tags(r1["tags"], seed_id=7000 + idx, hw_key=hw_key)
        z = pack_inner_tlv_buffer(r1["tag_order"], tmap, bytes.fromhex(r1["xor_key_hex"]))
        rep = parse_inner_tlv_clean(z)
        hashes_ok = all(rep["tags"].get(t) == v for t, v in LOCKED_APK_INTEGRITY_HASH_TAGS.items())
        checked.append({
            "hw_key": hw_key,
            "brand": rep["tags"][9],
            "model": rep["tags"][10],
            "total_tags": len(rep["tags"]),
            "hashes_ok": hashes_ok,
        })
    return {
        "ok": all(c["total_tags"] == 310 and c["hashes_ok"] for c in checked),
        "assets_dir": str(cfg.assets_dir),
        "models_verified": len(checked),
        "sample": checked[:4],
    }
