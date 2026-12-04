#!/usr/bin/env python3
"""
Shopee Video Studio V2 — 3-Layer Multi-Model Device Profile Provisioner (`b1_len = 76 B`, SDK 6500)
==================================================================================================
Provides:
  - Layer 1 (`HARDWARE_TEMPLATES`): 12 popular Android phone templates in Vietnam with market weights.
  - Layer 2 (`generate_multi_model_device_tags`): Deterministic per-device unique identity across 32 tags
    (serial, UUIDs, GAID, Android ID hashes, Wi-Fi MAC + EUI-64 IPv6, BSSID/SSID, LAN IP, boot/uptime,
     APK random install dirs, SPC_F) + 21 hardware-synchronized tags.
  - Layer 3 (`LOCKED_APK_INTEGRITY_HASH_TAGS`): Locks all 14 APK 3.86.40 / libshpssdk.so SDK 6500
    integrity hashes and sanitizes 9 runtime context tags so `/v3/shpsec/report` issues `b1_len = 76 B`.
  - `provision_device_profile(...)`: Runs Stage-A (`65533` -> `/v3/config` -> `65530` -> `65535 R1`
    -> `/v3/shpsec/report` -> `4095/58` -> `65535 R2`) on Qiling ARM64 and saves `device_token.txt`,
    `enc_dat.bin`, `properties.json`, `tags_310.json` into the target profile directory.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import copy
import gc
import hashlib
import json
import logging
import os
import random
import shutil
import struct
import sys
import time
import uuid
import zlib
from pathlib import Path
from typing import Any

import tls_client

POOL_DIR = Path(__file__).resolve().parent


def _resolve_path(env_key: str, *candidates: str) -> str:
    val = (os.getenv(env_key) or "").strip()
    if val:
        return val
    for cand in candidates:
        if cand and Path(cand).exists():
            return cand
    return candidates[0] if candidates else ""


def _default_s22_assets_candidates() -> list[str]:
    cands = [
        str(POOL_DIR / "assets"),
        "/opt/svs/native/s22_assets",
    ]
    for parent in POOL_DIR.parents:
        v2_assets = parent / "v2" / "signer-pool" / "assets"
        if v2_assets.is_dir():
            cands.append(str(v2_assets))
            break
    return cands


ASSETS_DIR = Path(
    _resolve_path(
        "SVS_S22_ASSETS_DIR",
        *_default_s22_assets_candidates(),
    )
)
ROOTFS_PATH = _resolve_path("SVS_ROOTFS_PATH", "/opt/svs/native/arm64_rootfs", r"D:\APP\MinShopee\arm64_rootfs")
SIGNER_SRC_DIR = _resolve_path(
    "SVS_SIGNER_SRC_DIR",
    "/opt/svs/native/signer_src",
    r"D:\APP\MinShopee\02_UPLOAD_KY_BANG_PC_QILING",
)
S22_LIVE_SO = str(ASSETS_DIR / "libshpssdk_s22_live.so")
S22_Z_BIN_PATH = str(ASSETS_DIR / "s22_z.bin")
S22_CMD_MAP_PATH = str(ASSETS_DIR / "s22_full_cmd_map.json")
_ALNUM_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_LOG = logging.getLogger("svs.device_gen_3layer")

# Diverse Vietnamese residential ISP IPv6 /48 pools & DNS resolvers for Tag 326
_VN_ISP_NETWORKS: tuple[dict[str, Any], ...] = (
    {
        "ipv6_base": "2402:800",
        "dns_v6": ("2402:800:20ff:109c::1", "2402:800:20ff:305a::3"),
        "dns_v4": ("203.113.131.1", "203.113.131.2"),
    },
    {
        "ipv6_base": "2405:4802",
        "dns_v6": ("2405:4800::1", "2405:4800::2"),
        "dns_v4": ("203.162.4.190", "203.162.4.191"),
    },
    {
        "ipv6_base": "2405:4803",
        "dns_v6": ("2405:4803:0:1::1", "2405:4803:0:2::1"),
        "dns_v4": ("210.245.24.20", "210.245.24.22"),
    },
    {
        "ipv6_base": "2001:ee0",
        "dns_v6": ("2001:ee0:1::1", "2001:ee0:2::1"),
        "dns_v4": ("203.162.0.181", "203.162.0.11"),
    },
)

# ==============================================================================
# LAYER 3: 14 APK 3.86.40 / libshpssdk.so SDK 6500 Integrity Hashes (LOCKED)
# ==============================================================================
LOCKED_APK_INTEGRITY_HASH_TAGS: dict[int, str] = {
    57: "c3fc81dcd167767de022d9cf935e4cb235f9e13a9b62e508903a87d992f7483d",
    61: "0efde111a560f04fb73e18fd00cc8afa",
    67: "c3979e010d385b34729193cbaa8df707",
    138: "7e14145932de1e11546a37e8bc6a9697",
    164: "8634e717ef74d79cf92307d223ed48fd9beca6fa",
    182: "0efde111a560f04fb73e18fd00cc8afa",
    201: "d087e72912fba064cafa78dc34aea839",
    228: "ff7e9168ceab58f1e904e0236b83fd19",
    229: "07031c0267bec5653a79b371028f5a90",
    235: "d087e72912fba064cafa78dc34aea839",
    258: "3c037e232e9889821fdd26306ca1b34dca061ec5649d1af76fc578266d08b7c2",
    266: "6e8173a7849bd1c8391b583811ae6620",
    321: "6fa3b5e5f31f5cc76c9686f110c266fa",
    8213: "095086702d0ddfb3d20f2fa0977cbcd41437bd59b8018c3f548846b22308ed47",
}

# ==============================================================================
# LAYER 1: 12 Popular Android Hardware Templates
# ==============================================================================
HARDWARE_TEMPLATES: dict[str, dict[str, Any]] = {
    "samsung_s23_ultra_SM_S918B": {
        "weight_pct": 12,
        "brand": "samsung",
        "model": "SM-S918B",
        "name": "dm3qxxx",
        "device": "dm3q",
        "board": "kalama",
        "hardware": "qcom",
        "soc_model": "SM8550",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "S918BXXS7CXK1",
        "display_id": "BP2A.250605.031.A3.S918BXXS7CXK1",
        "fingerprint": "samsung/dm3qxxx/dm3q:16/BP2A.250605.031.A3/S918BXXS7CXK1:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.149-android13-8-31998796-abS918BXXS7CXK1",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 740",
        "gl_version": "OpenGL ES 3.2 V@0676.52 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2316,1080,450",
        "screen_modes": '["1440,3088", "1080,2316", "720,1544"]',
        "ram_str": "12GB,11754823680B,6124892160B",
        "rom_str": "256GB,1912057286,238786536960B,114381981696B",
        "build_host": "SWDH4812",
        "build_flavor": "dm3qxxx-user",
        "keyboard_tts": '["com.google.android.tts","com.samsung.android.honeyboard"]',
        "home_pkgs": "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d",
    },
    "samsung_s22_ultra_SM_S908U1": {
        "weight_pct": 10,
        "brand": "samsung",
        "model": "SM-S908U1",
        "name": "b0quew",
        "device": "b0q",
        "board": "taro",
        "hardware": "qcom",
        "soc_model": "SM8450",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "S908U1UESAGZH3",
        "display_id": "BP2A.250605.031.A3.S908U1UESAGZH3",
        "fingerprint": "samsung/b0quew/b0q:16/BP2A.250605.031.A3/S908U1UESAGZH3:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.10.236-android12-9-31998796-abS908U1UESAGZH3",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 730",
        "gl_version": "OpenGL ES 3.2 V@0615.98 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2316,1080,450",
        "screen_modes": '["1440,3088", "1080,2316", "720,1544"]',
        "ram_str": "8GB,7571587072B,4422512640B",
        "rom_str": "128GB,1702057286,111786536960B,14381981696B",
        "build_host": "SWDMC202",
        "build_flavor": "b0quew-user",
        "keyboard_tts": '["com.google.android.tts","com.samsung.android.honeyboard"]',
        "home_pkgs": "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d",
    },
    "samsung_s24_ultra_SM_S928B": {
        "weight_pct": 8,
        "brand": "samsung",
        "model": "SM-S928B",
        "name": "e3qxxx",
        "device": "e3q",
        "board": "pineapple",
        "hardware": "qcom",
        "soc_model": "SM8650",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "S928BXXS4AXK2",
        "display_id": "BP2A.250605.031.A3.S928BXXS4AXK2",
        "fingerprint": "samsung/e3qxxx/e3q:16/BP2A.250605.031.A3/S928BXXS4AXK2:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "6.1.75-android14-11-31998796-abS928BXXS4AXK2",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 750",
        "gl_version": "OpenGL ES 3.2 V@0762.12 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2340,1080,450",
        "screen_modes": '["1440,3120", "1080,2340", "720,1560"]',
        "ram_str": "12GB,11754823680B,6324892160B",
        "rom_str": "256GB,1912057286,238786536960B,124381981696B",
        "build_host": "SWDH5104",
        "build_flavor": "e3qxxx-user",
        "keyboard_tts": '["com.google.android.tts","com.samsung.android.honeyboard"]',
        "home_pkgs": "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d",
    },
    "samsung_a54_SM_A546E": {
        "weight_pct": 7,
        "brand": "samsung",
        "model": "SM-A546E",
        "name": "a54xnsxx",
        "device": "a54x",
        "board": "s5e8835",
        "hardware": "exynos8835",
        "soc_model": "s5e8835",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "A546EXXS9CXK1",
        "display_id": "BP2A.250605.031.A3.A546EXXS9CXK1",
        "fingerprint": "samsung/a54xnsxx/a54x:16/BP2A.250605.031.A3/A546EXXS9CXK1:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.148-android13-8-31998796-abA546EXXS9CXK1",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "ARM",
        "gpu_renderer": "Mali-G68 MP5",
        "gl_version": "OpenGL ES 3.2 v1.r44p0-01eac0.1072a7691b99313a43b24782f6215c2d",
        "vk_driver_info": "ARM Mali-G68 Vulkan 1.3.264 r44p0-01eac0",
        "screen_res": "2340,1080,450",
        "screen_modes": '["1080,2340", "720,1560"]',
        "ram_str": "8GB,7571587072B,3822512640B",
        "rom_str": "128GB,1702057286,111786536960B,34381981696B",
        "build_host": "SWDH3912",
        "build_flavor": "a54xnsxx-user",
        "keyboard_tts": '["com.google.android.tts","com.samsung.android.honeyboard"]',
        "home_pkgs": "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d",
    },
    "samsung_a55_SM_A556E": {
        "weight_pct": 5,
        "brand": "samsung",
        "model": "SM-A556E",
        "name": "a55xnsxx",
        "device": "a55x",
        "board": "s5e8845",
        "hardware": "s5e8845",
        "soc_model": "s5e8845",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "A556EXXS5AXK3",
        "display_id": "BP2A.250605.031.A3.A556EXXS5AXK3",
        "fingerprint": "samsung/a55xnsxx/a55x:16/BP2A.250605.031.A3/A556EXXS5AXK3:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "6.1.75-android14-11-31998796-abA556EXXS5AXK3",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Samsung",
        "gpu_renderer": "ANGLE (Samsung Xclipse 530) on Vulkan 1.3.264",
        "gl_version": "OpenGL ES 3.2 ANGLE 2.1.21912",
        "vk_driver_info": "Samsung Xclipse 530 Vulkan 1.3.264",
        "screen_res": "2340,1080,450",
        "screen_modes": '["1080,2340", "720,1560"]',
        "ram_str": "8GB,7571587072B,4122512640B",
        "rom_str": "128GB,1702057286,111786536960B,44381981696B",
        "build_host": "SWDH4110",
        "build_flavor": "a55xnsxx-user",
        "keyboard_tts": '["com.google.android.tts","com.samsung.android.honeyboard"]',
        "home_pkgs": "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d",
    },
    "xiaomi_13_pro_2210132G": {
        "weight_pct": 10,
        "brand": "Xiaomi",
        "model": "2210132G",
        "name": "nuwa_global",
        "device": "nuwa",
        "board": "kalama",
        "hardware": "qcom",
        "soc_model": "SM8550",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "OS2.0.102.0.VMBMIXM",
        "display_id": "BP2A.250605.031.A3.OS2.0.102.0.VMBMIXM",
        "fingerprint": "Xiaomi/nuwa_global/nuwa:16/BP2A.250605.031.A3/OS2.0.102.0.VMBMIXM:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.148-android13-8-31998796-ab2210132G",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 740",
        "gl_version": "OpenGL ES 3.2 V@0676.52 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2400,1080,440",
        "screen_modes": '["1440,3200", "1080,2400", "720,1600"]',
        "ram_str": "12GB,11811160064B,5912481792B",
        "rom_str": "256GB,1841295312,242128773120B,98412584960B",
        "build_host": "pangu-build-component-system-218490",
        "build_flavor": "nuwa_global-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.miui.home,com.miui.gallery",
    },
    "xiaomi_14_23127PN0CG": {
        "weight_pct": 8,
        "brand": "Xiaomi",
        "model": "23127PN0CG",
        "name": "houji_global",
        "device": "houji",
        "board": "pineapple",
        "hardware": "qcom",
        "soc_model": "SM8650",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "OS2.0.105.0.VNCMIXM",
        "display_id": "BP2A.250605.031.A3.OS2.0.105.0.VNCMIXM",
        "fingerprint": "Xiaomi/houji_global/houji:16/BP2A.250605.031.A3/OS2.0.105.0.VNCMIXM:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "6.1.75-android14-11-31998796-ab23127PN0CG",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 750",
        "gl_version": "OpenGL ES 3.2 V@0762.12 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2670,1200,460",
        "screen_modes": '["1200,2670", "1080,2400"]',
        "ram_str": "12GB,11811160064B,6212481792B",
        "rom_str": "256GB,1841295312,242128773120B,108412584960B",
        "build_host": "pangu-build-component-system-309124",
        "build_flavor": "houji_global-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.miui.home,com.miui.gallery",
    },
    "redmi_note13_pro_2312DRA50G": {
        "weight_pct": 12,
        "brand": "Xiaomi",
        "model": "2312DRA50G",
        "name": "garnet_global",
        "device": "garnet",
        "board": "parrot",
        "hardware": "qcom",
        "soc_model": "SM7435",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "OS2.0.4.0.VNRMIXM",
        "display_id": "BP2A.250605.031.A3.OS2.0.4.0.VNRMIXM",
        "fingerprint": "Redmi/garnet_global/garnet:16/BP2A.250605.031.A3/OS2.0.4.0.VNRMIXM:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.148-android13-8-31998796-ab2312DRA50G",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 710",
        "gl_version": "OpenGL ES 3.2 V@0615.98 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2712,1220,480",
        "screen_modes": '["1220,2712", "1080,2400"]',
        "ram_str": "8GB,7571587072B,3922512640B",
        "rom_str": "256GB,1841295312,242128773120B,112412584960B",
        "build_host": "pangu-build-component-system-182940",
        "build_flavor": "garnet_global-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.miui.home,com.miui.gallery",
    },
    "oppo_find_x6_pro_PGEM10": {
        "weight_pct": 8,
        "brand": "OPPO",
        "model": "PGEM10",
        "name": "OP5929L1",
        "device": "OP5929L1",
        "board": "kalama",
        "hardware": "qcom",
        "soc_model": "SM8550",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "P.1684201_1402",
        "display_id": "BP2A.250605.031.A3.P.1684201_1402",
        "fingerprint": "OPPO/OP5929L1/OP5929L1:16/BP2A.250605.031.A3/P.1684201_1402:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.148-android13-8-31998796-abPGEM10",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 740",
        "gl_version": "OpenGL ES 3.2 V@0676.52 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2412,1080,450",
        "screen_modes": '["1440,3168", "1080,2412", "720,1608"]',
        "ram_str": "16GB,15811160064B,8912481792B",
        "rom_str": "256GB,1841295312,242128773120B,118412584960B",
        "build_host": "dg02-pool05-kvm82",
        "build_flavor": "OP5929L1-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.android.launcher,com.coloros.gallery3d",
    },
    "oppo_reno10_pro_CPH2525": {
        "weight_pct": 8,
        "brand": "OPPO",
        "model": "CPH2525",
        "name": "OP595DL1",
        "device": "OP595DL1",
        "board": "lahaina",
        "hardware": "qcom",
        "soc_model": "SM7325",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "S.1492811_2104",
        "display_id": "BP2A.250605.031.A3.S.1492811_2104",
        "fingerprint": "OPPO/CPH2525/OP595DL1:16/BP2A.250605.031.A3/S.1492811_2104:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.4.242-android12-9-31998796-abCPH2525",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "Qualcomm",
        "gpu_renderer": "Adreno (TM) 642L",
        "gl_version": "OpenGL ES 3.2 V@0530.51 (GIT@0c393b63cf, I94e2bd5684, 1746191168) (Date:05/02/25)",
        "vk_driver_info": "Driver Build: 0c393b63cf, I94e2bd5684, 1746191168\nDate: 05/02/25\nCompiler Version: EV031.36.08.33\nDriver Branch: \n",
        "screen_res": "2412,1080,450",
        "screen_modes": '["1080,2412", "720,1608"]',
        "ram_str": "12GB,11811160064B,5812481792B",
        "rom_str": "256GB,1841295312,242128773120B,104412584960B",
        "build_host": "dg02-pool03-kvm19",
        "build_flavor": "OP595DL1-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.android.launcher,com.coloros.gallery3d",
    },
    "vivo_x100_pro_V2309A": {
        "weight_pct": 6,
        "brand": "vivo",
        "model": "V2309A",
        "name": "PD2324",
        "device": "PD2324",
        "board": "k6989v1_64",
        "hardware": "mt6989",
        "soc_model": "MT6989",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "compiler08051921",
        "display_id": "BP2A.250605.031.A3 release-keys",
        "fingerprint": "vivo/PD2324/PD2324:16/BP2A.250605.031.A3/compiler08051921:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "6.1.75-android14-11-31998796-abV2309A",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "ARM",
        "gpu_renderer": "Immortalis-G720 MC12",
        "gl_version": "OpenGL ES 3.2 v1.r47p0-01eac0.4a8f12c9d0e1b3a5f7c2184e90b34c11",
        "vk_driver_info": "ARM Immortalis-G720 Vulkan 1.3.264 r47p0-01eac0",
        "screen_res": "2800,1260,480",
        "screen_modes": '["1260,2800", "1080,2400"]',
        "ram_str": "16GB,15811160064B,9112481792B",
        "rom_str": "512GB,1841295312,484128773120B,218412584960B",
        "build_host": "bbk-build-server-108",
        "build_flavor": "PD2324-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.bbk.launcher2,com.vivo.gallery",
    },
    "google_pixel_8_pro": {
        "weight_pct": 6,
        "brand": "google",
        "model": "Pixel 8 Pro",
        "name": "husky",
        "device": "husky",
        "board": "husky",
        "hardware": "husky",
        "soc_model": "Tensor G3",
        "os_release": "16",
        "sdk_int": "36",
        "build_id": "BP2A.250605.031.A3",
        "incremental": "12289401",
        "display_id": "BP2A.250605.031.A3",
        "fingerprint": "google/husky/husky:16/BP2A.250605.031.A3/12289401:user/release-keys",
        "build_utc_sec": "1786621068",
        "kernel_rel": "5.15.148-android14-11-31998796-abhusky",
        "kernel_ver": "#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
        "gpu_vendor": "ARM",
        "gpu_renderer": "Mali-G715",
        "gl_version": "OpenGL ES 3.2 v1.r46p0-01eac0.7d2e91f0a4b8c3d5e6f1298a47c30b19",
        "vk_driver_info": "ARM Mali-G715 Vulkan 1.3.264 r46p0-01eac0",
        "screen_res": "2992,1344,480",
        "screen_modes": '["1344,2992", "1008,2244"]',
        "ram_str": "12GB,11811160064B,6012481792B",
        "rom_str": "128GB,1702057286,111786536960B,54381981696B",
        "build_host": "abfarm-release-rbe-64-00182",
        "build_flavor": "husky-user",
        "keyboard_tts": '["com.google.android.tts","com.google.android.inputmethod.latin"]',
        "home_pkgs": "com.android.settings,com.google.android.apps.nexuslauncher,com.google.android.apps.photos",
    },
}


# Qualcomm Adreno templates verified 100% live b1_len == 76 against Shopee /v3/shpsec/report
# (matching the Qualcomm S22 Ultra libshpssdk_s22_live.so / s22_z.bin capture).
LIVE_VERIFIED_76B_HW_KEYS: tuple[str, ...] = (
    "samsung_s23_ultra_SM_S918B",
    "samsung_s22_ultra_SM_S908U1",
    "samsung_s24_ultra_SM_S928B",
    "xiaomi_13_pro_2210132G",
    "xiaomi_14_23127PN0CG",
    "redmi_note13_pro_2312DRA50G",
    "oppo_find_x6_pro_PGEM10",
    "oppo_reno10_pro_CPH2525",
)


def allocate_hw_for_seed(seed_id: int) -> str:
    """Deterministically picks one of the live-verified 76B Qualcomm templates by market share weights."""
    weighted_keys: list[str] = []
    for hw_key in LIVE_VERIFIED_76B_HW_KEYS:
        meta = HARDWARE_TEMPLATES[hw_key]
        weighted_keys.extend([hw_key] * int(meta.get("weight_pct", 8)))
    idx = int(hashlib.sha256(f"slot_assign_{seed_id}".encode()).hexdigest()[:8], 16) % len(weighted_keys)
    return weighted_keys[idx]


def resolve_hw_key(hw_key: str | None, seed_id: int) -> str:
    """Validate hw_key strictly: accept None/'', 'auto', or an exact HARDWARE_TEMPLATES key."""
    if hw_key is not None and not isinstance(hw_key, str):
        raise ValueError(f"invalid_hw_key: {hw_key!r}")
    raw = (hw_key or "").strip()
    if not raw or raw == "auto":
        return allocate_hw_for_seed(seed_id)
    if raw not in HARDWARE_TEMPLATES:
        raise ValueError(f"invalid_hw_key: {raw}")
    return raw


def generate_spc_f(seed_id: int, hw_key: str = "", profile_name: str = "") -> str:
    """Generate a unique 32-char alphanumeric SPC_F per device seed/profile."""
    rng = random.Random(f"spc_f_76b_{seed_id}_{hw_key}_{profile_name}")
    return "".join(rng.choices(_ALNUM_CHARS, k=32))


def _det_hex(seed_str: str, length: int = 32) -> str:
    h = hashlib.sha256(seed_str.encode("utf-8")).hexdigest()
    while len(h) < length:
        h += hashlib.sha256(h.encode("utf-8")).hexdigest()
    return h[:length]


def _det_uuid(seed_str: str) -> str:
    h = _det_hex(seed_str, 32)
    return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-a{h[17:20]}-{h[20:32]}"


def _det_mac(seed_str: str, local_admin: bool = True) -> str:
    b = bytearray(hashlib.sha256(seed_str.encode("utf-8")).digest()[:6])
    if local_admin:
        b[0] = (b[0] & 0xFE) | 0x02
    else:
        b[0] = b[0] & 0xFC
    return ":".join(f"{x:02x}" for x in b)


def _mac_to_fe80(mac: str) -> str:
    parts = [int(x, 16) for x in mac.split(":")]
    parts[0] ^= 0x02
    eui = [parts[0], parts[1], parts[2], 0xFF, 0xFE, parts[3], parts[4], parts[5]]
    g1 = (eui[0] << 8) | eui[1]
    g2 = (eui[2] << 8) | eui[3]
    g3 = (eui[4] << 8) | eui[5]
    g4 = (eui[6] << 8) | eui[7]
    return f"fe80::{g1:x}:{g2:x}:{g3:x}:{g4:x}"


def _det_b64_dir(seed_str: str) -> str:
    raw = hashlib.sha256(seed_str.encode("utf-8")).digest()[:16]
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_risk_token_info(risk_token: str) -> dict[str, Any]:
    tok = (risk_token or "").strip()
    parts = tok.split("|")
    if len(parts) < 5:
        return {"valid": False, "risk_token_len": len(tok), "b1_len": -1}

    def _b64d(s: str) -> bytes:
        return base64.b64decode(s + ("=" * ((-len(s)) % 4)))

    try:
        b0 = _b64d(parts[0])
        b1 = _b64d(parts[1])
    except (binascii.Error, ValueError):
        return {"valid": False, "risk_token_len": len(tok), "b1_len": -1}
    return {
        "valid": True,
        "risk_token_len": len(tok),
        "part0_len": len(b0),
        "b1_len": len(b1),
        "tail": parts[2:],
    }


def parse_inner_tlv_clean(zlib_bytes: bytes) -> dict[str, Any]:
    decomp = zlib.decompress(zlib_bytes)
    pos = 0
    entries: list[tuple[int, int, bytes]] = []
    while pos + 8 <= len(decomp):
        t, l = struct.unpack_from("<II", decomp, pos)
        if not (1 <= t <= 20000) or pos + 8 + l > len(decomp):
            break
        entries.append((t, l, decomp[pos + 8 : pos + 8 + l]))
        pos += 8 + l

    xor_key = [0, 0, 0, 0]
    for t, l, raw_val in entries:
        if t == 119 and l >= 4:
            xor_key = [raw_val[i] ^ b"1001"[i] for i in range(4)]
            break
    if xor_key == [0, 0, 0, 0]:
        for t, l, raw_val in entries:
            if t == 9 and l >= 4:
                xor_key = [raw_val[i] ^ b"sams"[i] for i in range(4)]
                break
            if t == 10 and l >= 4:
                xor_key = [raw_val[i] ^ b"SM-S"[i] for i in range(4)]
                break

    tag_order: list[int] = []
    tags_map: dict[int, str] = {}
    for t, _val_len, raw_val in entries:
        tag_order.append(t)
        body = raw_val[:-1] if (raw_val and raw_val[-1] == 0) else raw_val
        dec = bytes(b ^ xor_key[i % 4] for i, b in enumerate(body))
        tags_map[t] = dec.decode("utf-8", errors="replace").rstrip("\x00")

    return {
        "zlib_len": len(zlib_bytes),
        "decomp_len": len(decomp),
        "xor_key_hex": bytes(xor_key).hex(),
        "tag_order": tag_order,
        "tags": tags_map,
    }


def load_ground_truth_4_frames(zbin_path: str = S22_Z_BIN_PATH) -> list[dict[str, Any]]:
    with open(zbin_path, "rb") as f:
        raw = f.read()
    frames: list[dict[str, Any]] = []
    pos = 0
    idx = 0
    while pos + 4 <= len(raw):
        sz = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        fbytes = raw[pos : pos + sz]
        pos += sz
        info = parse_inner_tlv_clean(fbytes)
        info["frame_index"] = idx
        frames.append(info)
        idx += 1
    return frames


def generate_multi_model_device_tags(
    base_tags: dict[int, str],
    seed_id: int,
    hw_key: str,
    spc_f: str | None = None,
    now_ms: int | None = None,
    round_idx: int = 1,
    is_65530: bool = False,
) -> dict[int, str]:
    if hw_key not in HARDWARE_TEMPLATES:
        raise ValueError(f"invalid_hw_key: {hw_key}")
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    hw = HARDWARE_TEMPLATES[hw_key]
    spc_f_val = (spc_f or "").strip() or generate_spc_f(seed_id, hw_key)
    rng = random.Random(f"multi_model_76b_{hw_key}_{seed_id}")
    tags = copy.deepcopy(base_tags)

    if hw["brand"].lower() in ("xiaomi", "oppo", "vivo", "google"):
        serial = "".join(rng.choices("0123456789abcdef", k=12))
    else:
        serial = "R5C" + "".join(rng.choices("0123456789ABCDEFGHJKLMNPQRSTUVWXYZ", k=8))

    wlan_mac = _det_mac(f"wlan_{seed_id}_{hw_key}", local_admin=True)
    fe80_ip = _mac_to_fe80(wlan_mac)
    bssid_5g = _det_mac(f"bssid_{seed_id}_{hw_key}", local_admin=False)
    bssid_2g = bssid_5g[:-1] + ("d" if bssid_5g[-1] != "d" else "e")
    ssid = f"FPT_{rng.randint(100, 999)}"
    gaid = _det_uuid(f"gaid_{seed_id}_{hw_key}")
    uuid_t4 = _det_uuid(f"t4_{seed_id}_{hw_key}")
    uuid_t91 = _det_uuid(f"t91_{seed_id}_{hw_key}")
    uuid_t92 = _det_uuid(f"t92_{seed_id}_{hw_key}")
    apk_dir_218 = _det_b64_dir(f"dir218_{seed_id}_{hw_key}")
    apk_dir_219 = _det_b64_dir(f"dir219_{seed_id}_{hw_key}")
    lan_octet = rng.choice((0, 1, 2, 10, 31, 100))
    lan_gw = f"192.168.{lan_octet}.1"
    lan_net = f"192.168.{lan_octet}.0/24"
    lan_ip = f"192.168.{lan_octet}.{rng.randint(10, 240)}"
    boot_epoch_ms = now_ms - rng.randint(180_000_000, 500_000_000)
    boot_epoch_sec = boot_epoch_ms // 1000
    elapsed_ms = now_ms - boot_epoch_ms
    uptime_ms = int(elapsed_ms * 0.25)

    def _set(t: int, val: str) -> None:
        if t in tags:
            tags[t] = val

    # Layer 3: Sanitize 9 runtime context tags
    _set(28, "sec_charging")
    _set(95, "/data/user/0/com.shopee.vn/files")
    _set(109, "[]")
    _set(117, f"/data/app/~~{apk_dir_218}/com.shopee.vn-{apk_dir_219}/lib/arm64/libshpssdk.so")
    _set(215, "com.shopee.vn")
    _set(224, "u:r:untrusted_app:s0:c183,c256,c512,c768")
    _set(226, "/system/bin/app_process64")
    _set(383, "unlabeled")

    # Layer 2: Dynamic timestamps & SPC_F
    _set(29, str(now_ms))
    _set(148, str(now_ms - 475))
    _set(149, str(now_ms - 21))
    base_173 = 2497708763 + ((now_ms % 100000) * 10) + (1024 if round_idx > 1 else 0)
    _set(173, str(base_173))
    _set(267, f"{now_ms - 532}-{uuid.uuid4()}")

    if 256 in tags:
        if is_65530:
            tags[256] = json.dumps({"sdf": spc_f_val}, separators=(",", ":"))
        else:
            tags[256] = json.dumps({"afName": "", "mmpName": "", "sdf": spc_f_val})

    # Layer 2: Per-device unique identifiers
    _set(2, wlan_mac)
    _set(156, wlan_mac)
    _set(296, fe80_ip)
    _set(3, serial)
    _set(4, uuid_t4)
    _set(5, _det_hex(f"t5_{seed_id}_{hw_key}", 32))
    _set(6, _det_hex(f"t6_{seed_id}_{hw_key}", 32))
    _set(7, _det_hex(f"t7_{seed_id}_{hw_key}", 32))
    _set(8, str(boot_epoch_ms))
    _set(169, str(boot_epoch_ms))
    _set(170, str(boot_epoch_sec))
    _set(220, str(boot_epoch_sec - 1))
    _set(15, bssid_5g)
    _set(16, ssid)
    _set(34, json.dumps([f"{ssid},{bssid_5g}", f"2.4hz ,{bssid_2g}"], separators=(",", ":")))
    _set(64, lan_ip)
    _set(91, uuid_t91)
    _set(92, uuid_t92)
    _set(218, apk_dir_218)
    _set(219, apk_dir_219)
    _set(
        236,
        json.dumps({"at": "0", "new_id": f"{_det_hex(f'nid1_{seed_id}', 16)}-{_det_hex(f'nid2_{seed_id}', 16)}", "vi": "0"}),
    )
    _set(311, str(elapsed_ms))
    _set(312, str(uptime_ms))
    _set(145, json.dumps({"elapsedRealtime": str(elapsed_ms), "uptime": str(uptime_ms)}, indent=4))

    if 326 in tags:
        isp = rng.choice(_VN_ISP_NETWORKS)
        v6_prefix = f"{isp['ipv6_base']}:{rng.randint(0x1000, 0x9FFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
        eui64_suffix = fe80_ip.split("::", 1)[1]
        slaac_v6 = f"{v6_prefix}:{eui64_suffix}"
        temp_v6 = (
            f"{v6_prefix}:{rng.randint(0x1000, 0xFFFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
            f":{rng.randint(0x1000, 0xFFFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
        )
        dns_list = ",".join(f"/{d}" for d in (*isp["dns_v6"], *isp["dns_v4"]))
        tags[326] = (
            f'["{{InterfaceName: wlan0 LinkAddresses: [ {fe80_ip}/64,{slaac_v6}/64,{temp_v6}/64,{lan_ip}/24 ] '
            f'DnsAddresses: [ {dns_list} ] Domains: null MTU: 0 '
            f'ServerAddress: /{lan_gw} TcpBufferSizes: 2097152,4194304,16777216,2097152,4194304,8388608 '
            f'Routes: [ fe80::/64 -> :: wlan0 mtu 0,::/0 -> fe80::1 wlan0 mtu 0,{v6_prefix}::/64 -> :: wlan0 mtu 0,{lan_net} -> 0.0.0.0 wlan0 mtu 0,0.0.0.0/0 -> {lan_gw} wlan0 mtu 0 ]}}"]'
        )

    # Layer 1: Synchronized hardware model tags
    _set(9, hw["brand"])
    _set(52, hw["brand"])
    _set(10, hw["model"])
    _set(12, hw["os_release"])
    _set(17, hw["fingerprint"])
    _set(18, hw["keyboard_tts"])
    _set(23, hw["screen_res"])
    _set(243, hw["screen_modes"])
    _set(35, hw["ram_str"])
    _set(36, hw["rom_str"])
    _set(47, f"{hw['incremental']},{hw['incremental']}")
    _set(48, hw["display_id"])
    _set(49, hw["build_utc_sec"])
    _set(51, hw["hardware"])
    _set(53, hw["name"])
    _set(59, hw["board"])
    _set(60, hw["device"])
    _set(83, hw["gpu_vendor"])
    _set(84, hw["gpu_renderer"])
    _set(85, hw["gl_version"])
    _set(90, hw["sdk_int"])
    _set(127, hw["sdk_int"])
    _set(96, hw["home_pkgs"])
    _set(185, hw["soc_model"])
    _set(248, f"Dalvik/2.1.0 (Linux; U; Android {hw['os_release']}; {hw['model']} Build/{hw['build_id']})")
    _set(252, hw["kernel_rel"])
    _set(253, hw["kernel_ver"])
    _set(346, hw["gpu_renderer"])
    _set(354, hw["vk_driver_info"])
    _set(8193, hw["build_id"])
    _set(8194, hw["incremental"])
    _set(8268, hw["build_host"])
    _set(8269, hw["build_flavor"])
    _set(8323, hw["soc_model"])

    if 41 in tags:
        try:
            t41 = json.loads(tags[41])
            t41["N7"] = f"Linux localhost {hw['kernel_rel']} {hw['kernel_ver']} aarch64 Toybox"
            if "frida" in t41:
                t41["frida"]["frida_charact_files"] = []
            if "injectso" in t41:
                so_list = [
                    "libmessagedigestwrapper.so",
                    "libreact_render_mounting.so",
                    "libmmcafx.so",
                    "libnative-aurora.so",
                    "libreact_render_core.so",
                    "libreact_render_componentregistry.so",
                    "libreact_render_imagemanager.so",
                    "librrc_text.so",
                    "libtoolChecker.so",
                    "libmedia_sdk.so",
                ]
                t41["injectso"] = {f"com.shopee.vn-{apk_dir_219}": so_list}
            tags[41] = json.dumps(t41, separators=(",", ":"))
        except Exception as exc:
            _LOG.error("Failed to patch tag 41 for hw=%s seed=%s: %s", hw_key, seed_id, exc)
            raise ValueError(f"failed to patch tag 41: {exc}") from exc

    if 56 in tags:
        try:
            t56_obj = json.loads(tags[56])
            t14 = t56_obj[0]["T14"]
            t14["S3"] = serial
            t14["gaid"] = gaid
            t14["S9"] = hw["brand"]
            t14["S60"] = hw["device"]
            t14["S61"] = LOCKED_APK_INTEGRITY_HASH_TAGS[61]
            t14["S89"] = hw["sdk_int"]
            t14["S48"] = hw["display_id"]
            t14["S47"] = f"{hw['incremental']},{hw['incremental']}"
            t14["S49"] = f"{hw['build_utc_sec']}000"
            t14["S29"] = str(now_ms - 321)
            t14["S51"] = hw["hardware"]
            t14["S53"] = hw["name"]
            t14["S52"] = hw["brand"]
            t14["S10"] = hw["model"]
            t14["S12"] = hw["os_release"]
            t14["S59"] = hw["board"]
            t14["S17"] = hw["fingerprint"]
            tags[56] = json.dumps(t56_obj, separators=(",", ":"))
        except Exception as exc:
            _LOG.error("Failed to patch tag 56 for hw=%s seed=%s: %s", hw_key, seed_id, exc)
            raise ValueError(f"failed to patch tag 56: {exc}") from exc

    # Layer 3: Lock all 14 APK integrity hashes
    for locked_tag, locked_val in LOCKED_APK_INTEGRITY_HASH_TAGS.items():
        if locked_tag in tags:
            tags[locked_tag] = locked_val

    return tags


def pack_inner_tlv_buffer(tag_order: list[int], tags_map: dict[int, str], xor_key_4b: bytes) -> bytes:
    chunks = []
    for t in tag_order:
        if t not in tags_map:
            continue
        clean_s = tags_map[t].rstrip("\x00")
        raw_b = clean_s.encode("utf-8")
        enc_b = bytes(raw_b[i] ^ xor_key_4b[i % 4] for i in range(len(raw_b))) + b"\x00"
        chunks.append(struct.pack("<II", t, len(enc_b)) + enc_b)
    return zlib.compress(b"".join(chunks))


def pack_tlv_65533(pc_raw_zlib: bytes, model: str, brand: str) -> bytes:
    d = zlib.decompress(pc_raw_zlib)
    pos = 0
    xor_key = None
    while pos + 8 <= len(d):
        t, l = struct.unpack_from("<II", d, pos)
        raw = d[pos + 8 : pos + 8 + l]
        if t == 10 and l == 10:
            xor_key = bytes(raw[i] ^ b"SM-S908U1\x00"[i] for i in range(4))
            break
        if t == 52 and l == 8:
            xor_key = bytes(raw[i] ^ b"samsung\x00"[i] for i in range(4))
            break
        pos += 8 + l
    if not xor_key:
        xor_key = b"\x12\x34\x56\x78"

    chunks = []
    for t, val_str in ((10, model), (52, brand)):
        raw_b = val_str.encode("utf-8")
        enc_b = bytes(raw_b[i] ^ xor_key[i % 4] for i in range(len(raw_b))) + b"\x00"
        chunks.append(struct.pack("<II", t, len(enc_b)) + enc_b)
    return zlib.compress(b"".join(chunks))


def _ensure_signer_paths() -> None:
    if str(POOL_DIR) not in sys.path:
        sys.path.insert(0, str(POOL_DIR))
    for p in (
        SIGNER_SRC_DIR,
        str(Path(SIGNER_SRC_DIR) / "tests"),
        str(Path(SIGNER_SRC_DIR).parent),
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
    """
    Runs Stage-A (`65533` -> `/v3/config` -> `65530` -> `65535 R1` -> `/v3/shpsec/report`
    -> `4095/58` -> `65535 R2`) for `(seed_id, hw_key)` and writes a complete 3-Layer 76B device profile
    (`device_token.txt`, `enc_dat.bin`, `properties.json`, `tags_310.json`) atomically to `out_base_dir / profile_name`.
    """
    t0 = time.perf_counter()
    hw_key = resolve_hw_key(hw_key, seed_id)
    if not Path(S22_LIVE_SO).is_file():
        return {"ok": False, "error": "missing_asset: libshpssdk_s22_live.so"}
    if not Path(S22_Z_BIN_PATH).is_file():
        return {"ok": False, "error": "missing_asset: s22_z.bin"}
    if not Path(S22_CMD_MAP_PATH).is_file():
        return {"ok": False, "error": "missing_asset: s22_full_cmd_map.json"}

    hw = HARDWARE_TEMPLATES[hw_key]
    spc_f_val = (spc_f or "").strip() or generate_spc_f(seed_id, hw_key, profile_name)

    _ensure_signer_paths()
    from qiling_runtime import build_exp9_device_props, load_s22_native_6500_signer_bundle

    Exp9UnifiedLiveSigner, _, _, S22Native6500QilingSigner = load_s22_native_6500_signer_bundle(
        signer_src_dir=SIGNER_SRC_DIR,
        assets_dir=ASSETS_DIR,
    )

    with open(S22_CMD_MAP_PATH, encoding="utf-8") as f:
        s22_cmd_map = json.load(f)
    s22_frames = load_ground_truth_4_frames(S22_Z_BIN_PATH)

    props = build_exp9_device_props(seed_id)
    props["ro.product.model"] = hw["model"]
    props["ro.product.brand"] = hw["brand"]
    props["ro.product.name"] = hw["name"]
    props["ro.product.device"] = hw["device"]
    props["ro.product.board"] = hw["board"]
    props["ro.hardware"] = hw["hardware"]
    props["ro.build.version.release"] = hw["os_release"]
    props["ro.build.version.sdk"] = hw["sdk_int"]
    props["ro.build.id"] = hw["build_id"]
    props["ro.build.date.utc"] = hw["build_utc_sec"]
    props["ro.build.version.incremental"] = hw["incremental"]
    props["ro.build.display.id"] = hw["display_id"]
    props["ro.build.fingerprint"] = hw["fingerprint"]
    props["app_version_name"] = "3.86.40"
    props["app_version_code"] = 38640
    props["sdk_ver"] = 6500
    props["seed_id"] = seed_id
    props["hw_template"] = hw_key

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
        so_path=S22_LIVE_SO,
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

    def hook_aes_3layer(ql):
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
                            tmap = generate_multi_model_device_tags(
                                tmpl["tags"], seed_id, hw_key, spc_f=spc_f_val, now_ms=now_ms, round_idx=1, is_65530=True
                            )
                        elif state["phase"] == "65535_r1":
                            tmpl = s22_frames[2]
                            tmap = generate_multi_model_device_tags(
                                tmpl["tags"], seed_id, hw_key, spc_f=spc_f_val, now_ms=now_ms, round_idx=1, is_65530=False
                            )
                        else:
                            tmpl = s22_frames[3]
                            tmap = generate_multi_model_device_tags(
                                tmpl["tags"], seed_id, hw_key, spc_f=spc_f_val, now_ms=now_ms, round_idx=2, is_65530=False
                            )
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

    # Sync deterministic properties from generated Layer 1/2 tags so signing matches tags_310.json
    r1_tags = r1_tlv["tags"]
    serial_val = r1_tags.get(3, "")
    mac_val = r1_tags.get(2, "")
    props["android_id"] = r1_tags.get(5, props.get("android_id", ""))
    props["ro.serialno"] = serial_val
    props["ro.boot.serialno"] = serial_val
    props["wifi_mac"] = mac_val
    props["mac_addr"] = mac_val
    props["local_ip"] = r1_tags.get(64, props.get("local_ip", ""))
    props["gaid"] = _det_uuid(f"gaid_{seed_id}_{hw_key}")
    props["apk_rand1"] = r1_tags.get(218, props.get("apk_rand1", ""))
    props["apk_rand2"] = r1_tags.get(219, props.get("apk_rand2", ""))
    props["ro.product.manufacturer"] = hw["brand"]
    props["soc"] = hw["soc_model"]
    props["gl_vendor"] = hw["gpu_vendor"]
    props["gl_renderer"] = hw["gpu_renderer"]
    props["gl_version"] = hw["gl_version"]
    props["gpu"] = f"{hw['gpu_renderer']}|{hw['gpu_vendor']}|{hw['gl_version']}"
    props["screen"] = hw["screen_res"]
    ram_parts = [p.strip().rstrip("B") for p in str(hw.get("ram_str", "")).split(",")]
    if len(ram_parts) >= 3 and ram_parts[1].isdigit() and ram_parts[2].isdigit():
        props["ram"] = f"{ram_parts[1]}|{ram_parts[2]}"
    props["spc_f"] = spc_f_val
    props["b1_len"] = rt_info["b1_len"]
    props["risk_token_len"] = rt_info["risk_token_len"]

    target_root = Path(out_base_dir) if out_base_dir else (POOL_DIR / "generated_profiles")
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
    assert Path(S22_LIVE_SO).is_file(), f"missing {S22_LIVE_SO}"
    assert Path(S22_Z_BIN_PATH).is_file(), f"missing {S22_Z_BIN_PATH}"
    assert Path(S22_CMD_MAP_PATH).is_file(), f"missing {S22_CMD_MAP_PATH}"
    frames = load_ground_truth_4_frames(S22_Z_BIN_PATH)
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
        "assets_dir": str(ASSETS_DIR),
        "models_verified": len(checked),
        "sample": checked[:4],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        res = run_self_test()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        sys.exit(0 if res["ok"] else 1)
