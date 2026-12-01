"""
Self-contained S22 Ultra SDK 6500 Qiling runtime package for `v2/signer-pool/`.

Extracts the runtime classes & constants required by `device_gen_3layer.py`
(`S22_171_LIBS`, `S22_CB51_MAP`, `load_s22_real_getprop`, `build_exp9_device_props`,
`Exp10AAblationSigner`, `S22ExactTraceReplaySigner`, `S22Native6500QilingSigner`)
so production provisioning has ZERO dependency on `v2/tests/`.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
import struct
import sys
import time
import types
import uuid
import zlib
from pathlib import Path
from typing import Any

POOL_DIR = Path(__file__).resolve().parent.parent


def resolve_assets_dir(assets_dir: str | Path | None = None) -> Path:
    if assets_dir:
        return Path(assets_dir)
    env_dir = (os.getenv("SVS_S22_ASSETS_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    for cand in (POOL_DIR / "assets", Path("/opt/svs/native/s22_assets")):
        if cand.is_dir():
            return cand
    for parent in POOL_DIR.parents:
        v2_assets = parent / "v2" / "signer-pool" / "assets"
        if v2_assets.is_dir():
            return v2_assets
    return POOL_DIR / "assets"


S22_171_LIBS: list[str] = [
    "libmessagedigestwrapper.so", "libreact_render_mounting.so", "libmmcafx.so", "libnative-aurora.so",
    "libreact_render_core.so", "libifd-native-lib.so", "libreact_render_componentregistry.so",
    "libreact_render_imagemanager.so", "librrc_text.so", "libtoolChecker.so", "libfbjni.so",
    "libshpssdk.so", "libmedia_sdk.so", "libsszmediasdk.so", "libreact_render_attributedstring.so",
    "libalc_minimp4_muxer.so", "libreact_debug.so", "libreact_render_debug.so", "libreflect.so",
    "librrc_image.so", "libscannative.so", "libstacklens.so", "librrc_view.so", "librrc_scrollview.so",
    "librtc_voice_engine.so", "libvad-native-lib.so", "libreact_render_textlayoutmanager.so",
    "libvideoperf.so", "libmediatransportsdk.so", "libreact_codegen_rncore.so", "libmigoo-tracker-mmap.so",
    "libreact_render_telemetry.so", "libglog_init.so", "libjscinstance.so", "libjsijniprofiler_v2.so",
    "libfb_v2.so", "liblogging-mmap.so", "libjsinspector_v2.so", "libshadowhook.so", "libyoga.so",
    "libio.so", "libPNCT.so", "librrc_textinput.so", "libsszrtmp.so", "libluban-nativeleak.so",
    "libvideoperf-trace-jsi.so", "libreact_newarchdefaults_fabric.so", "libavif_android.so",
    "libreactnativejni_v2.so", "libmedia_common.so", "libreact_newarchdefaults.so", "libhermes.so",
    "libnative-crash.so", "libmmcxlog.so", "liblinker.so", "libbytehook.so", "libnative-filters.so",
    "libzbar.so", "libmmcplayersdk.so", "libbinder_call.so", "libnative-imagetranscoder.so",
    "librrc_unimplementedview.so", "libjserrorhandler.so", "libkef.so", "libSargeras.so",
    "libimagepipeline.so", "libreactnativejni.so", "libreact_utils.so", "libreactnativeblob.so",
    "librninstance.so", "libfolly_json.so", "librrc_root.so", "libshopeeaegis.so", "libSulfuras.so",
    "libGXAnalyzeDREAndroid.so", "libc++_shared.so", "libreflect_v2.so", "libsspaudioengine.so",
    "libreact_render_animations.so", "libffmpegsz.so", "libfork_unwind_binary.so", "libmedia_mmc.so",
    "libreact_nativemodule_core.so", "libglog_init_v2.so", "libNornTarget.so",
    "libhermes-executor-release.so", "librrc_native.so", "libshp_weaknetwork.so", "libeuler.so",
    "libmedia_mmu.so", "librrc_legacyviewmanagerinterop.so", "libfolly_runtime.so", "libsszffmpegdec.so",
    "libtracker-mmap.so", "libun7zip.so", "libmarsxlog.so", "libyoga_v2.so", "libfeniks.so",
    "libfastjsstack.so", "libshadowhook_nothing.so", "libglog_v2.so", "libjsi.so", "libjsiexecutor.so",
    "libanr.so", "libfabricjni.so", "libhermesinstancejni.so", "libjscexecutor_v2.so", "liblooper.so",
    "libjnihook.so", "libreact_config.so", "libspxlog.so", "libuimanagerjni.so",
    "libturbomodulejsijni.so", "libffmpegsztool.so", "libiconv.so", "libfork_unwind.so",
    "libunwind-android-base.so", "libnorn.so", "libnative_image_processor.so", "liblogger.so",
    "libhummer-hermes_new.so", "libmapbufferjni.so", "libbsdiff-lib.so", "librrc_feeds.so",
    "libfbjni_v2.so", "libSNNEngine.so", "libvideoperf-trace.so", "librtmp.so", "libxdl.so",
    "libsrt.so", "liblivpo.so", "libreactperfloggerjni.so", "libaffinity.so", "libglog.so",
    "libjsinspector.so", "libreact_render_runtimescheduler.so", "libluban-java-stacktrace.so",
    "libyuv.so", "libmmkv.so", "libruntimeexecutor.so", "libluban-unwind.so",
    "libcronet.102.0.5005.61.so", "libeuler_engine_jni.so", "libreact_render_mapbuffer.so",
    "libshopee_rn_jsi.so", "libcpu.so", "libreact_render_leakchecker.so", "libreact_render_graphics.so",
    "libkoom-java.so", "libreactnativeblob_v2.so", "libsszenc.so", "libsszhardwarebuffer.so",
    "libluajit.so", "libSPMagicSDK.so", "libspmgaar.so", "libwatermark.so", "libsszrawquicjni.so",
    "libnative-ic-auto-capture.so", "libhermes_executor_v2.so", "libjsijniprofiler.so", "libfb.so",
    "libfaststack.so", "libjson.so", "liblogger_v2.so", "libreact_render_uimanager.so",
    "libreact_render_scheduler.so", "libreact_render_templateprocessor.so", "libshook.so",
    "libsszgraphicbuffer.so", "libzstd-jni-1.5.7-6.so", "libnative-silent-pw.so", "libndkcamera.so",
    "libharfbuzz.so", "libpquic.so",
]

S22_CB51_MAP: dict[str, str] = {
    "com.google.android.gms": "1609470180_1793320528174",
    "com.android.vending": "1609470159_1793949492308",
    "com.sec.android.app.samsungapps": "1609468446_1793320531330",
    "com.facebook.orca": "",
    "com.zing.zalo": "",
    "com.ss.android.ugc.trill": "1795279013981_440822764",
    "com.facebook.katana": "1609470730_1793597380234",
    "com.zing.mp3": "",
}

HIGH_TAG_RULE_MAP: dict[int, dict[str, Any]] = {
    8192: {"prop_key": "ro.build.product", "group": "build_identity", "in_19_tags": False},
    8193: {"prop_key": "ro.build.id", "group": "baseline_19", "in_19_tags": True},
    8194: {"prop_key": "ro.build.version.incremental", "group": "baseline_19", "in_19_tags": True},
    8195: {"prop_key": "ro.build.type", "group": "baseline_19", "in_19_tags": True},
    8205: {"prop_key": "ro.crypto.state", "group": "baseline_19", "in_19_tags": True},
    8206: {"prop_key": "dalvik.vm.dex2oat-flags", "group": "dalvik_art", "in_19_tags": False},
    8211: {"prop_key": "ro.rpmb.board", "group": "soc_security", "in_19_tags": False},
    8213: {"prop_key": "ro.boot.vbmeta.digest", "group": "verified_boot", "in_19_tags": False},
    8222: {"prop_key": "persist.sys.wifi.last_report_time", "group": "dynamic_persist_ts", "in_19_tags": False},
    8223: {"prop_key": "persist.sys.ota.last_screenoff", "group": "dynamic_persist_ts", "in_19_tags": False},
    8267: {"prop_key": "ro.build.user", "group": "baseline_19", "in_19_tags": True},
    8268: {"prop_key": "ro.build.host", "group": "baseline_19", "in_19_tags": True},
    8269: {"prop_key": "ro.build.flavor", "group": "baseline_19", "in_19_tags": True},
    8284: {"prop_key": "dalvik.vm.isa.arm64.features", "group": "dalvik_art", "in_19_tags": False},
    8285: {"prop_key": "dalvik.vm.isa.arm.features", "group": "dalvik_art", "in_19_tags": False},
    8286: {"prop_key": "dalvik.vm.isa.arm64.variant", "group": "baseline_19", "in_19_tags": True},
    8287: {"prop_key": "dalvik.vm.isa.arm.variant", "group": "baseline_19", "in_19_tags": True},
    8288: {"prop_key": "ro.boot.vbmeta.device_state", "group": "baseline_19", "in_19_tags": True},
    8289: {"prop_key": "ro.boot.verifiedbootstate", "group": "baseline_19", "in_19_tags": True},
    8290: {"prop_key": "ro.boot.flash.locked", "group": "baseline_19", "in_19_tags": True},
    8291: {"prop_key": "ro.boot.veritymode", "group": "baseline_19", "in_19_tags": True},
    8292: {"prop_key": "ro.secureboot.lockstate", "group": "verified_boot", "in_19_tags": False},
    8295: {"prop_key": "gsm.current.phone-type", "group": "telephony_boot", "in_19_tags": False},
    8296: {"prop_key": "ro.boot.bootdevice", "group": "baseline_19", "in_19_tags": True},
    8297: {"prop_key": "ro.boot.boot_devices", "group": "telephony_boot", "in_19_tags": False},
    8298: {"prop_key": "ro.bootmode", "group": "telephony_boot", "in_19_tags": False},
    8322: {"prop_key": "ro.soc.manufacturer", "group": "baseline_19", "in_19_tags": True},
    8323: {"prop_key": "ro.soc.model", "group": "baseline_19", "in_19_tags": True},
    8325: {"prop_key": "persist.logd.size", "group": "logd_powerup", "in_19_tags": False},
    8326: {"prop_key": "persist.logd.size.crash", "group": "logd_powerup", "in_19_tags": False},
    8327: {"prop_key": "persist.logd.size.main", "group": "logd_powerup", "in_19_tags": False},
    8328: {"prop_key": "ro.boot.warranty_bit", "group": "baseline_19", "in_19_tags": True},
    8329: {"prop_key": "ro.vendor.boot.warranty_bit", "group": "warranty_knox", "in_19_tags": False},
    8330: {"prop_key": "ro.vendor.warranty_bit", "group": "warranty_knox", "in_19_tags": False},
    8331: {"prop_key": "ro.warranty_bit", "group": "baseline_19", "in_19_tags": True},
    8332: {"prop_key": "ro.runtime.firstboot", "group": "dynamic_persist_ts", "in_19_tags": False},
    8348: {"prop_key": "persist.sys.powerup_reason", "group": "logd_powerup", "in_19_tags": False},
    8349: {"prop_key": "ro.sys.powerup_reason", "group": "logd_powerup", "in_19_tags": False},
    8350: {"prop_key": "ro.product.first_api_level", "group": "api_levels", "in_19_tags": False},
    8351: {"prop_key": "ro.board.first_api_level", "group": "api_levels", "in_19_tags": False},
    8352: {"prop_key": "ro.vendor.api_level", "group": "api_levels", "in_19_tags": False},
    8353: {"prop_key": "ro.board.api_level", "group": "api_levels", "in_19_tags": False},
    8354: {"prop_key": "dev.mnt.blk.system.lib64.bootstrap", "group": "dev_mnt_blk", "in_19_tags": False},
    8355: {"prop_key": "dev.mnt.blk.system.lib64.drm", "group": "dev_mnt_blk", "in_19_tags": False},
    8356: {"prop_key": "dev.mnt.blk.system.lib64.hw", "group": "dev_mnt_blk", "in_19_tags": False},
    8357: {"prop_key": "dev.mnt.blk.system.lib64.hwasan", "group": "dev_mnt_blk", "in_19_tags": False},
    8360: {"prop_key": "dev.mnt.blk.system_ext.bin.hw", "group": "dev_mnt_blk", "in_19_tags": False},
    8362: {"prop_key": "ro.product.product.model", "group": "baseline_19", "in_19_tags": True},
}

LOW_TAG_SYSPROP_KEYS: list[str] = [
    "ro.product.product.brand",
    "ro.serialno",
    "ro.boot.serialno",
    "ril.serialnumber",
    "ro.kernel.androidboot.serialno",
    "persist.vendor.radio.ss.hashed_last_iccid1",
    "vendor.camera.sensor.rearMain.fuseID",
    "vendor.camera.sensor.frontMain.fuseID",
    "vendor.camera.sensor.w.fuseID",
    "vendor.camera.sensor.f.fuseID",
]

_BASE_DEVICE_MODELS: list[dict[str, Any]] = [
    {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-S908N",
        "device": "b0q", "board": "taro", "hardware": "qcom",
        "soc": "Qualcomm Technologies, Inc SM8450",
        "gl_vendor": "Qualcomm",
        "gl_renderer": "Adreno (TM) 730",
        "gl_version": "OpenGL ES 3.2 V@0615.0 (GIT@9a2e1f1, I1a2b3c, 1690000000)",
        "gpu": "Adreno (TM) 730|Qualcomm|OpenGL ES 3.2 V@0615.0",
        "screen": "1080,2340,450,2.8125,442.45,444.12",
        "ram": "12582912000|5242880000", "storage_gb": 256,
        "sdk": "34", "release": "14",
        "build_prefix": "S908NKSU2DXD1", "build_id": "UP1A.231005.007",
        "camera_list": ["1,1.8,5.4,4000,3000", "0,2.2,2.2,3264,2448"],
    },
    {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-S908U1",
        "device": "b0q", "board": "taro", "hardware": "qcom",
        "soc": "Qualcomm Technologies, Inc SM8450",
        "gl_vendor": "Qualcomm",
        "gl_renderer": "Adreno (TM) 730",
        "gl_version": "OpenGL ES 3.2 V@0615.0 (GIT@4f51c02, I7d8e9a, 1695000000)",
        "gpu": "Adreno (TM) 730|Qualcomm|OpenGL ES 3.2 V@0615.0",
        "screen": "1080,2340,450,2.8125,442.45,444.12",
        "ram": "12582912000|5120000000", "storage_gb": 256,
        "sdk": "34", "release": "14",
        "build_prefix": "S908U1UES4DXD1", "build_id": "UP1A.231005.007",
        "camera_list": ["1,1.8,5.4,4000,3000", "0,2.2,2.2,3264,2448"],
    },
    {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-S918B",
        "device": "dm3q", "board": "kalama", "hardware": "qcom",
        "soc": "Qualcomm Technologies, Inc SM8550",
        "gl_vendor": "Qualcomm",
        "gl_renderer": "Adreno (TM) 740",
        "gl_version": "OpenGL ES 3.2 V@0702.0 (GIT@11d20b8, I2c3d4e, 1701000000)",
        "gpu": "Adreno (TM) 740|Qualcomm|OpenGL ES 3.2 V@0702.0",
        "screen": "1440,3088,600,3.75,500.0,501.2",
        "ram": "12582912000|5800000000", "storage_gb": 512,
        "sdk": "34", "release": "14",
        "build_prefix": "S918BXXU3CXE3", "build_id": "UP1A.231005.007",
        "camera_list": ["1,1.7,6.3,4080,3060", "0,2.2,2.4,4000,3000"],
    },
    {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-S928B",
        "device": "e3q", "board": "pineapple", "hardware": "qcom",
        "soc": "Qualcomm Technologies, Inc SM8650",
        "gl_vendor": "Qualcomm",
        "gl_renderer": "Adreno (TM) 750",
        "gl_version": "OpenGL ES 3.2 V@0744.0 (GIT@8a7c12d, I5f6a7b, 1708000000)",
        "gpu": "Adreno (TM) 750|Qualcomm|OpenGL ES 3.2 V@0744.0",
        "screen": "1440,3120,600,3.75,505.1,505.4",
        "ram": "12582912000|6100000000", "storage_gb": 512,
        "sdk": "34", "release": "14",
        "build_prefix": "S928BXXU1AXB5", "build_id": "UP1A.231005.007",
        "camera_list": ["1,1.7,6.3,4080,3060", "0,2.2,2.4,4000,3000"],
    },
    {
        "brand": "samsung", "manufacturer": "samsung", "model": "SM-A546E",
        "device": "a54x", "board": "s5e8835", "hardware": "exynos1380",
        "soc": "Samsung Exynos 1380",
        "gl_vendor": "ARM",
        "gl_renderer": "Mali-G68 MP5",
        "gl_version": "OpenGL ES 3.2 v1.r38p1-01eac0",
        "gpu": "Mali-G68 MP5|ARM|OpenGL ES 3.2 v1.r38p1",
        "screen": "1080,2340,420,2.625,403.0,403.5",
        "ram": "8388608000|3600000000", "storage_gb": 128,
        "sdk": "34", "release": "14",
        "build_prefix": "A546EXXU7BXD1", "build_id": "UP1A.231005.007",
        "camera_list": ["1,1.8,5.1,4080,3060", "0,2.2,2.8,3264,2448"],
    },
]

_WIFI_SSID_PREFIXES = [
    "VNPT_", "FPT_Telecom_", "Viettel_", "TP-Link_5G_", "ASUS_", "Tenda_", "HomeWifi_", "Cafe_5G_"
]


def _det_rand_b64_token(seed_int: int, length: int = 18) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    rng = random.Random(seed_int)
    return "".join(rng.choice(alphabet) for _ in range(length))


def build_exp9_device_props(seed_idx: int = 901) -> dict[str, Any]:
    """Self-contained base device properties generator (parity with exp9/exp10a)."""
    rng = random.Random(int(time.time() * 1000) ^ (seed_idx * 104729 + 0x5A5A))
    tpl = _BASE_DEVICE_MODELS[seed_idx % len(_BASE_DEVICE_MODELS)]

    android_id = rng.randbytes(8).hex()
    gsf_id = rng.randbytes(8).hex().upper()
    gaid = str(uuid.UUID(bytes=rng.randbytes(16), version=4))
    mmpid = str(uuid.UUID(bytes=rng.randbytes(16), version=4))
    firebase_id = f"{uuid.UUID(bytes=rng.randbytes(16), version=4)}:{rng.randbytes(4).hex()}"
    serial_no = f"R{rng.randint(3, 9)}CT{rng.randint(1000000, 9999999)}"
    mac_addr = ":".join(["02"] + [f"{rng.randint(0, 255):02x}" for _ in range(5)])
    local_ip = f"192.168.{rng.randint(1, 5)}.{rng.randint(10, 240)}"
    widevine_id = hashlib.sha256(f"wv:{android_id}:{gsf_id}:{seed_idx}".encode()).hexdigest()
    play_integrity_sig = hashlib.sha256(f"pi:{android_id}:{tpl['model']}".encode()).hexdigest()[:32]

    bssid1 = ":".join(["02"] + [f"{rng.randint(0, 255):02x}" for _ in range(5)])
    bssid2 = ":".join(["06"] + [f"{rng.randint(0, 255):02x}" for _ in range(5)])
    ssid1 = f"{rng.choice(_WIFI_SSID_PREFIXES)}{rng.randint(100, 9999)}"
    ssid2 = f"{rng.choice(_WIFI_SSID_PREFIXES)}{rng.randint(100, 9999)}"
    wifi_list = [f"{ssid1},{bssid1}", f"{ssid2},{bssid2}"]

    ime_choices = [
        ["com.samsung.android.honeyboard", "com.google.android.googlequicksearchbox"],
        ["com.samsung.android.honeyboard", "com.google.android.inputmethod.latin"],
        ["com.samsung.android.honeyboard"],
    ]
    ime_list = rng.choice(ime_choices)

    fingerprint = (
        f"{tpl['brand']}/{tpl['device']}xxx/{tpl['device']}:{tpl['release']}/"
        f"{tpl['build_id']}/{tpl['build_prefix']}:user/release-keys"
    ).replace("b0qxxx", "b0quew")

    seed_u = int(hashlib.sha256(f"{android_id}:{seed_idx}".encode()).hexdigest()[:16], 16)
    apk_rand1 = _det_rand_b64_token(seed_u ^ 0xA11, 18)
    apk_rand2 = _det_rand_b64_token(seed_u ^ 0xB22, 18)
    install_ts = rng.randint(1728000000000, 1761000000000)

    return {
        "ro.product.model": tpl["model"],
        "ro.product.brand": tpl["brand"],
        "ro.product.manufacturer": tpl["manufacturer"],
        "ro.product.name": "b0quew",
        "ro.product.device": tpl["device"],
        "ro.product.board": tpl["board"],
        "ro.hardware": tpl["hardware"],
        "ro.build.fingerprint": fingerprint,
        "ro.build.display.id": f"{tpl['build_id']}.{tpl['build_prefix']}",
        "ro.build.version.release": tpl["release"],
        "ro.build.version.sdk": tpl["sdk"],
        "ro.serialno": serial_no,
        "ro.boot.serialno": serial_no,
        "android_id": android_id,
        "gsf_id": gsf_id,
        "gsf_cid": "",
        "gaid": gaid,
        "mmpid": mmpid,
        "firebase_id": firebase_id,
        "mac_addr": mac_addr,
        "local_ip": local_ip,
        "widevine_id": widevine_id,
        "play_integrity_sig": play_integrity_sig,
        "soc": tpl["soc"],
        "gl_vendor": tpl["gl_vendor"],
        "gl_renderer": tpl["gl_renderer"],
        "gl_version": tpl["gl_version"],
        "gpu": tpl["gpu"],
        "screen": tpl["screen"],
        "ram": tpl["ram"],
        "storage_gb": tpl["storage_gb"],
        "camera_list": tpl["camera_list"],
        "wifi_list": wifi_list,
        "ime_list": ime_list,
        "ime_bitmask": "2",
        "apk_rand1": apk_rand1,
        "apk_rand2": apk_rand2,
        "apk_size": rng.randint(146_000_000, 159_500_000),
        "install_ts": install_ts,
        "app_uid": 10250 + (seed_u % 240),
        "app_version_code": 38527,
        "app_version_name": "3.85.27",
        "battery": f"5000000|{rng.randint(3750000, 4200000)}|{rng.randint(45, 96)}|{rng.randint(270, 325)}|Good",
        "fps": f"{rng.uniform(119.5, 120.0):.4f};{rng.uniform(119.5, 120.0):.4f};{rng.uniform(119.5, 120.0):.4f};{rng.uniform(119.5, 120.0):.4f}",
        "collect_ms": str(rng.randint(115, 220)),
        "user_apps_count": str(rng.randint(22, 60)),
        "sys_apps_count": str(rng.randint(240, 310)),
    }


def load_s22_real_getprop(assets_dir: str | Path | None = None) -> dict[str, str]:
    p = resolve_assets_dir(assets_dir) / "s22_real_getprop.txt"
    props: dict[str, str] = {}
    if not p.is_file():
        return props
    with open(p, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$", line.strip())
            if m:
                props[m.group(1)] = m.group(2)
    return props


_CACHED_SIGNER_BUNDLES: dict[tuple[str, str], tuple[type, type, type, type]] = {}


def load_s22_native_6500_signer_bundle(
    signer_src_dir: str = "",
    assets_dir: str | Path | None = None,
) -> tuple[type, type, type, type]:
    """
    Lazily constructs `(Exp9UnifiedLiveSigner, Exp10AAblationSigner,
    S22ExactTraceReplaySigner, S22Native6500QilingSigner)` backed by
    `v2/signer-pool/assets/` and `SVS_SIGNER_SRC_DIR` (never `v2/tests/`).
    """
    resolved_assets = resolve_assets_dir(assets_dir)
    resolved_src = (signer_src_dir or os.getenv("SVS_SIGNER_SRC_DIR") or "").strip()
    cache_key = (resolved_src, str(resolved_assets))
    if cache_key in _CACHED_SIGNER_BUNDLES:
        return _CACHED_SIGNER_BUNDLES[cache_key]

    if resolved_src:
        src_path = Path(resolved_src)
        for cand in (src_path / "tests", src_path / "tests" / "_archive", src_path, src_path.parent):
            if cand.is_dir() and str(cand) not in sys.path:
                sys.path.insert(0, str(cand))

    if "test_step2_inner_tlv_decrypt" not in sys.modules:
        stub = types.ModuleType("test_step2_inner_tlv_decrypt")
        stub.decrypt_enc_dat_file = lambda *a, **kw: ({}, b"")  # type: ignore[attr-defined]
        sys.modules["test_step2_inner_tlv_decrypt"] = stub

    from test_exp9_live_unisearch_check import Exp9UnifiedLiveSigner  # type: ignore
    from test_step3_exp4d_trace_kcldcfg_rules_8192 import build_s22_system_properties  # type: ignore
    from test_step3_exp4e_full_apk_parity import build_s22_complete_sysprops  # type: ignore

    def build_base_19_sysprops(raw_props: dict) -> dict:
        sp = build_s22_system_properties(raw_props)
        aid = raw_props.get("android_id", "9b8c7d6e5f4a3b2c")
        sp["net.hostname"] = f"android-{hashlib.md5((aid + '_host').encode()).hexdigest()[:16]}"
        sp["ro.boot.wificountrycode"] = "VN"
        sp["gsm.sim.operator.iso-country"] = "vn"
        sp["gsm.operator.iso-country"] = "vn"
        sp["ro.product.name"] = "b0quew"
        return sp

    def build_base_48_sysprops(raw_props: dict, meta: dict) -> dict:
        sp = build_s22_complete_sysprops(raw_props, meta)
        sp["ro.product.name"] = "b0quew"
        return sp

    def build_sysprops_for_case(case_mode: str, raw_props: dict, meta: dict) -> dict:
        p19 = build_base_19_sysprops(raw_props)
        p48 = build_base_48_sysprops(raw_props, meta)
        if case_mode == "19_tags":
            return dict(p19)
        if case_mode == "48_tags":
            return dict(p48)
        if case_mode == "19_plus_low_tag_sysprops":
            out = dict(p19)
            for k in LOW_TAG_SYSPROP_KEYS:
                if k in p48:
                    out[k] = p48[k]
            return out
        if case_mode == "19_plus_build_api_boot":
            out = dict(p19)
            include_groups = {
                "build_identity", "dalvik_art", "soc_security",
                "verified_boot", "telephony_boot", "warranty_knox", "api_levels",
            }
            for _, info in HIGH_TAG_RULE_MAP.items():
                if info["group"] in include_groups:
                    pk = info["prop_key"]
                    if pk in p48:
                        out[pk] = p48[pk]
            out["ro.product.product.brand"] = p48.get("ro.product.product.brand", "samsung")
            return out
        if case_mode == "48_minus_dynamic_and_blk":
            out = dict(p48)
            for rk in (
                "ro.serialno", "ro.boot.serialno", "ril.serialnumber",
                "ro.kernel.androidboot.serialno", "persist.sys.wifi.last_report_time",
                "persist.sys.ota.last_screenoff", "dev.mnt.blk.system.lib64.bootstrap",
                "dev.mnt.blk.system.lib64.drm", "dev.mnt.blk.system.lib64.hw",
                "dev.mnt.blk.system.lib64.hwasan", "dev.mnt.blk.system_ext.bin.hw",
            ):
                out.pop(rk, None)
            return out
        raise ValueError(f"Unknown case_mode: {case_mode}")

    class Exp10AAblationSigner(Exp9UnifiedLiveSigner):
        _instance = None

        def __init__(
            self,
            pre_init_mode: str = "19_tags",
            enable_tag_fixes: bool = True,
            override_tags_333_337: bool = False,
            **kwargs,
        ):
            self.enable_tag_fixes = enable_tag_fixes
            self.override_tags_333_337 = override_tags_333_337
            self._last_1546d8_args = (0, 0)
            super().__init__(pre_init_mode=pre_init_mode, **kwargs)
            if self.enable_tag_fixes and self.override_tags_333_337:
                self.ql.hook_address(self._hook_1546d8_entry, self.base_addr + 0x1546D8)
                self.ql.hook_address(self._hook_1546d8_exit, self.base_addr + 0x1549E8)

        def _build_sysprops_for_mode(self) -> dict:
            return build_sysprops_for_case(self.pre_init_mode, self.device_properties, self._profile_meta)

        def set_app_id(self, app_id=1001):
            if self.fn_set_app_id:
                if hasattr(self, "initial_sp"):
                    self.ql.arch.regs.sp = self.initial_sp
                self.ql.arch.regs.x0 = self.env_ptr
                self.ql.arch.regs.x1 = 0x12345678
                self.ql.arch.regs.x2 = app_id
                self.ql.arch.regs.lr = self.EXIT_ADDR
                self.ql.run(begin=self.fn_set_app_id, end=self.EXIT_ADDR, timeout=25000000)

        def execute_command(self, cmd_code: int, param_str: str = ""):
            self.pending_exception = 0

            class MockWvvvuvvv:
                def __init__(self, cmd, param):
                    self.wvvvuwuw = cmd
                    self.wvvvuwuu = param
                    self.wvvvuwuv = 0
                    self.wvvvuwwu = ""
                    self.wvvvuwwv = b""
                    self.wvvvuwww = b""
                    self.vwuuvwvw = None

            mock_obj = MockWvvvuvvv(cmd_code, param_str)
            self.current_mock_obj = mock_obj
            if hasattr(self, "initial_sp"):
                self.ql.arch.regs.sp = self.initial_sp
            self.ql.arch.regs.x0 = self.env_ptr
            self.ql.arch.regs.x1 = 0x12345678
            self.ql.arch.regs.x2 = 0x66667777
            self.ql.arch.regs.lr = self.EXIT_ADDR
            self.ql.run(begin=self.fn_init, end=self.EXIT_ADDR, timeout=25000000)
            return mock_obj

        def _hook_1546d8_entry(self, ql):
            self._last_1546d8_args = (int(ql.arch.regs.x1 & 0xFFFFFFFF), ql.arch.regs.x2)

        def _hook_1546d8_exit(self, ql):
            op, out_str_ptr = self._last_1546d8_args
            override_map = {4429: b"0", 4431: b"0", 4432: b"0", 4433: b"34,"}
            if op in override_map and out_str_ptr > 0x1000:
                b_val = override_map[op]
                short_buf = bytes([len(b_val) << 1]) + b_val + b"\x00" * (23 - len(b_val))
                ql.mem.write(out_str_ptr, short_buf[:24])
                ql.arch.regs.x0 = 1

        def refresh_vfs(self):
            super().refresh_vfs()
            if getattr(self, "enable_tag_fixes", True):
                self.vfs_dirs.update({"/proc/self/fdinfo", "/proc/fs", "/proc/fs/jbd2"})
                self.vfs_files["/proc/self/fdinfo/3"] = b"pos:\t0\nflags:\t02100000\nmnt_id:\t34\nino:\t1842\n"
                self.vfs_files["/proc/self/mounts"] = self.vfs_files.get(
                    "/proc/mounts",
                    b"/dev/block/dm-0 / system ro,relatime 0 0\nproc /proc proc rw,relatime,gid=3009,hidepid=2 0 0\n",
                )
                self.open_fds[3] = {
                    "path": "/system/framework/framework.jar",
                    "data": b"PK\x03\x04",
                    "pos": 0,
                    "is_urandom": False,
                }

        def hook_sscanf(self, ql):
            s_ptr = ql.arch.regs.x0
            fmt_ptr = ql.arch.regs.x1
            s_val = self._read_c_string(s_ptr, max_len=512) if s_ptr else ""
            fmt_val = self._read_c_string(fmt_ptr, max_len=128) if fmt_ptr else ""

            if fmt_val == "%*d %*d %d:%d %*s":
                m = re.match(r"^\s*\d+\s+\d+\s+(\d+):(\d+)\s+\S+", s_val)
                if m:
                    major, minor = int(m.group(1)), int(m.group(2))
                    if ql.arch.regs.x2:
                        ql.mem.write(ql.arch.regs.x2, struct.pack("<i", major))
                    if ql.arch.regs.x3:
                        ql.mem.write(ql.arch.regs.x3, struct.pack("<i", minor))
                    ql.arch.regs.x0 = 2
                    return

            if fmt_val == "loop%d-8":
                m = re.match(r"^loop(\d+)-8$", s_val.strip())
                if m and ql.arch.regs.x2:
                    ql.mem.write(ql.arch.regs.x2, struct.pack("<i", int(m.group(1))))
                    ql.arch.regs.x0 = 1
                    return
                ql.arch.regs.x0 = 0
                return

            if fmt_val == "%d":
                m = re.search(r"(-?\d+)", s_val)
                if m and ql.arch.regs.x2:
                    ql.mem.write(ql.arch.regs.x2, struct.pack("<i", int(m.group(1))))
                    ql.arch.regs.x0 = 1
                    return

            if "%d:%d" in fmt_val:
                m = re.search(r"(\d+):(\d+)", s_val)
                if m:
                    major, minor = int(m.group(1)), int(m.group(2))
                    if ql.arch.regs.x2:
                        ql.mem.write(ql.arch.regs.x2, struct.pack("<i", major))
                    if ql.arch.regs.x3:
                        ql.mem.write(ql.arch.regs.x3, struct.pack("<i", minor))
                    ql.arch.regs.x0 = 2
                    return

            ql.arch.regs.x0 = 0

        def hook_getauxval(self, ql):
            atype = ql.arch.regs.x0
            if atype == 0x1F:
                if not hasattr(self, "_auxv_execfn_ptr"):
                    self._auxv_execfn_ptr = self.curr_heap
                    self.curr_heap += 0x40
                    ql.mem.write(self._auxv_execfn_ptr, b"/system/bin/app_process64\x00")
                ql.arch.regs.x0 = self._auxv_execfn_ptr
                return
            if atype == 6:
                ql.arch.regs.x0 = 4096
                return
            if atype == 0x10:
                ql.arch.regs.x0 = 0x11FFF
                return
            if atype == 0x1A:
                ql.arch.regs.x0 = 0x181
                return
            ql.arch.regs.x0 = 0

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()
            if not getattr(self, "enable_tag_fixes", True):
                return

            self.libc_mocks["sscanf"] = self.hook_sscanf
            self.libc_mocks["__isoc99_sscanf"] = self.hook_sscanf
            self.libc_mocks["__fgets_chk"] = self.libc_mocks["fgets"]
            self.libc_mocks["getauxval"] = self.hook_getauxval

            orig_opendir = self.libc_mocks.get("opendir")
            orig_readlink = self.libc_mocks.get("readlink")
            orig_readlinkat = self.libc_mocks.get("readlinkat")
            orig_syscall = self.libc_mocks.get("syscall")

            def patched_opendir(ql):
                path_ptr = ql.arch.regs.x0
                path = self._read_c_string(path_ptr) if path_ptr else ""
                norm = self._normalize_vfs_path(path).rstrip("/") or "/"
                if norm in ("/proc/fs/jbd2", "/proc/self/fd"):
                    self.fd_counter += 1
                    fd = self.fd_counter
                    self.open_fds[fd] = {"path": norm, "data": b"", "pos": 0, "is_dir": True}
                    dir_ptr = self.curr_heap
                    self.curr_heap += 0x200
                    if norm == "/proc/fs/jbd2":
                        entries = [(".", 4), ("..", 4), ("dm-0-8", 4), ("sda31-8", 4)]
                    else:
                        entries = [(".", 4), ("..", 4), ("0", 10), ("1", 10), ("2", 10), ("3", 10), ("4", 10)]
                    self.open_dirs[dir_ptr] = {
                        "path": norm,
                        "entries": entries,
                        "idx": 0,
                        "fd": fd,
                        "dirent_buf": dir_ptr + 0x20,
                    }
                    ql.mem.write(dir_ptr, struct.pack("<i", fd))
                    ql.arch.regs.x0 = dir_ptr
                    return
                if orig_opendir:
                    return orig_opendir(ql)
                ql.arch.regs.x0 = 0

            def _resolve_fd3_readlink(ql, path: str, buf_ptr: int, bufsiz: int) -> bool:
                norm = self._normalize_vfs_path(path)
                if norm == "/proc/self/fd/3":
                    target = b"/system/framework/framework.jar"
                    if buf_ptr > 0x1000 and bufsiz > 0:
                        b = target[:bufsiz]
                        ql.mem.write(buf_ptr, b)
                        ql.arch.regs.x0 = len(b)
                        return True
                return False

            def patched_readlink(ql):
                path = self._read_c_string(ql.arch.regs.x0, max_len=512)
                if _resolve_fd3_readlink(ql, path, ql.arch.regs.x1, int(ql.arch.regs.x2)):
                    return
                if orig_readlink:
                    return orig_readlink(ql)

            def patched_readlinkat(ql):
                path = self._read_c_string(ql.arch.regs.x1, max_len=512)
                if _resolve_fd3_readlink(ql, path, ql.arch.regs.x2, int(ql.arch.regs.x3)):
                    return
                if orig_readlinkat:
                    return orig_readlinkat(ql)

            def patched_syscall(ql):
                sysno = int(ql.arch.regs.x0)
                if sysno == 78:
                    path = self._read_c_string(ql.arch.regs.x2, max_len=512)
                    if _resolve_fd3_readlink(ql, path, ql.arch.regs.x3, int(ql.arch.regs.x4)):
                        return
                if orig_syscall:
                    return orig_syscall(ql)

            self.libc_mocks["opendir"] = patched_opendir
            self.libc_mocks["fdopendir"] = patched_opendir
            self.libc_mocks["readlink"] = patched_readlink
            self.libc_mocks["readlinkat"] = patched_readlinkat
            self.libc_mocks["syscall"] = patched_syscall

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()
            if not getattr(self, "enable_tag_fixes", True):
                return

            def make_call_int_hook_v10(variant: str):
                def _hook(ql):
                    x1 = ql.arch.regs.x1
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    _, mname, _ = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    arg1 = self._get_jni_arg(ql, variant, 1)

                    if mname == "intValue" and x1 in self.integer_objects:
                        ql.arch.regs.x0 = self.integer_objects[x1]
                        return
                    elif mname == "size" and x1 in self.list_objects:
                        ql.arch.regs.x0 = len(self.list_objects[x1])
                        return
                    elif mname == "getIntExtra":
                        key = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        default_val = int(arg1 & 0xFFFFFFFF)
                        battery_ints = {
                            "level": 78, "scale": 100, "voltage": 4125, "temperature": 315,
                            "status": 3, "plugged": 0, "health": 2, "charge_counter": 3820000,
                            "max_charging_current": 0, "max_charging_voltage": 0,
                            "android.os.extra.CYCLE_COUNT": 142,
                        }
                        val = battery_ints.get(key, default_val)
                        self.battery_query_log.append((mname, key, val))
                        ql.arch.regs.x0 = val
                        return
                    elif mname in ("getIntProperty", "getLongProperty"):
                        prop_id = int(arg0 & 0xFFFFFFFF)
                        prop_map = {1: 3820000, 2: -340000, 3: -315000, 4: 78, 5: 14800000000}
                        val = prop_map.get(prop_id, 78)
                        self.battery_query_log.append((mname, prop_id, val))
                        ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF
                        return
                    elif mname == "canAuthenticate":
                        ql.arch.regs.x0 = 0
                        return
                    ql.arch.regs.x0 = 0

                return _hook

            for idx, var in ((49, "dot"), (50, "V"), (51, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallInt_exp10a_{var}", make_call_int_hook_v10(var)),
                )

            s22_supported_features_v10 = {
                "android.hardware.bluetooth", "android.hardware.bluetooth_le",
                "android.hardware.camera", "android.hardware.camera.any",
                "android.hardware.camera.autofocus", "android.hardware.camera.flash",
                "android.hardware.camera.front", "android.hardware.faketouch",
                "android.hardware.fingerprint", "android.hardware.location",
                "android.hardware.location.gps", "android.hardware.location.network",
                "android.hardware.microphone", "android.hardware.nfc",
                "android.hardware.screen.landscape", "android.hardware.screen.portrait",
                "android.hardware.sensor.accelerometer", "android.hardware.sensor.barometer",
                "android.hardware.sensor.compass", "android.hardware.sensor.gyroscope",
                "android.hardware.sensor.light", "android.hardware.sensor.proximity",
                "android.hardware.sensor.stepcounter", "android.hardware.sensor.stepdetector",
                "android.hardware.telephony", "android.hardware.telephony.gsm",
                "android.hardware.touchscreen", "android.hardware.touchscreen.multitouch",
                "android.hardware.touchscreen.multitouch.distinct",
                "android.hardware.touchscreen.multitouch.jazzhand",
                "android.hardware.usb.accessory", "android.hardware.usb.host",
                "android.hardware.wifi", "android.hardware.wifi.direct",
                "android.software.device_id_attestation",
                "android.hardware.keystore.app_attest_key",
                "android.hardware.strongbox_keystore",
                "android.hardware.biometrics.face",
            }

            def make_call_bool_hook_v10(variant: str):
                def _hook(ql):
                    x1 = ql.arch.regs.x1
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    cname, mname, _ = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    detail = mname
                    res = 0
                    if mname == "hasSystemFeature":
                        feat = self.jni_strings[arg0]["text"] if arg0 in self.jni_strings else ""
                        detail = f"hasSystemFeature({feat})"
                        res = 1 if (feat and feat in s22_supported_features_v10) else 0
                    elif mname == "booleanValue":
                        res = 1 if self.boolean_objects.get(x1, False) else 0
                    elif mname in (
                        "commit", "apply", "hasVibrator", "isKeyguardSecure",
                        "isDeviceSecure", "isHardwareDetected", "hasEnrolledFingerprints",
                        "isInteractive", "isWifiEnabled", "isConnectedOrConnecting",
                        "isProviderEnabled", "isEnabled", "isScreenHdr",
                        "isScreenWideColorGamut", "isConnected", "isAvailable",
                        "exists", "canRead", "isUp", "isCleartextTrafficPermitted",
                    ):
                        res = 1
                    if len(self.jni_call_trace["CallBooleanMethod"]) < 80:
                        self.jni_call_trace["CallBooleanMethod"].append(f"{cname}.{detail}={res}")
                    ql.arch.regs.x0 = res

                return _hook

            for idx, var in ((37, "dot"), (38, "V"), (39, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallBool_exp10a_{var}", make_call_bool_hook_v10(var)),
                )

    class S22ExactTraceReplaySigner(Exp10AAblationSigner):
        def __init__(self, spc_f: str, use_full_s22_getprop: bool = False, **kwargs):
            self.spc_f = spc_f
            self.use_full_s22_getprop = use_full_s22_getprop
            kwargs.pop("override_tags_333_337", None)
            super().__init__(override_tags_333_337=False, **kwargs)

        def refresh_vfs(self):
            super().refresh_vfs()
            for vfs_paths, fname in (
                (("/proc/self/mountinfo",), "s22_real_mountinfo.txt"),
                (("/proc/mounts", "/proc/self/mounts"), "s22_real_mounts.txt"),
                (("/proc/cpuinfo",), "s22_real_cpuinfo.txt"),
                (("/proc/meminfo",), "s22_real_meminfo.txt"),
                (("/proc/version",), "s22_real_version.txt"),
            ):
                fpath = resolved_assets / fname
                if fpath.is_file():
                    raw = fpath.read_bytes()
                    if fname == "s22_real_mountinfo.txt":
                        txt = raw.decode("utf-8", errors="replace")
                        txt = txt.replace("41 38 0:18 / /proc ", "41 34 0:22 / /proc ")
                        txt = txt.replace("38 37 254:6 / / ", "34 28 254:6 / / ")
                        raw = txt.encode("utf-8")
                    for vp in vfs_paths:
                        self.vfs_files[vp] = raw

            if getattr(self, "use_full_s22_getprop", False):
                real_gp = load_s22_real_getprop(resolved_assets)
                if real_gp:
                    self.clean_sysprops.update(real_gp)
                    self.clean_sysprops["sys.usb.state"] = "none"
                    self.clean_sysprops["sys.usb.config"] = "none"
                    self.clean_sysprops["persist.sys.usb.config"] = "none"
                    self.clean_sysprops["init.svc.adbd"] = "stopped"

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()

            def make_s22_exact_static_obj_hook(variant: str):
                def _hook(ql):
                    mid = ql.arch.regs.x2
                    minfo = self.method_map.get(mid, ("?", "?", "?"))
                    _, mname, _ = minfo
                    props = getattr(self, "device_properties", {})

                    if mname == "getString":
                        arg0 = self._get_jni_arg(ql, variant, 0)
                        arg1 = self._get_jni_arg(ql, variant, 1)
                        setting_key = ""
                        if arg1 in self.jni_strings:
                            setting_key = self.jni_strings[arg1]["text"]
                        elif arg0 in self.jni_strings:
                            setting_key = self.jni_strings[arg0]["text"]

                        aid = props.get("android_id", "9b8c7d6e5f4a3b2c")
                        boot_ts_ms = str((self._profile_meta["install_ts_sec"] - 45 * 86400) * 1000)
                        if setting_key == "android_id":
                            val = aid
                        elif setting_key in (
                            "adb_enabled", "adb_wifi_enabled", "development_settings_enabled",
                            "wait_for_debugger", "mock_location", "allow_mock_location",
                            "stay_on_while_plugged_in", "lockscreen.disabled", "bluetooth_on",
                            "install_non_market_apps", "accessibility_enabled", "touch_exploration_enabled",
                        ):
                            val = "0"
                        elif setting_key in (
                            "wifi_on", "cell_on", "usb_mass_storage_enabled", "mobile_data",
                            "data_roaming", "auto_time", "auto_time_zone", "flashlight_available",
                        ):
                            val = "1"
                        elif setting_key == "system_locales":
                            val = "vi-VN"
                        elif setting_key == "font_scale":
                            val = "1.0"
                        elif setting_key == "enabled_accessibility_services":
                            val = ""
                        elif setting_key in ("default_input_method", "enabled_input_methods"):
                            val = "com.samsung.android.honeyboard/.service.HoneyBoardService"
                        elif "boot_time" in setting_key or "timestamp_ms" in setting_key:
                            val = boot_ts_ms
                        else:
                            val = "0"
                        ql.arch.regs.x0 = self._make_jni_string(val)
                        return

                    if mname == "currentActivityThread":
                        ql.arch.regs.x0 = 0x88880002
                        return

                    if mname in ("vuwuuuvv", "vuwuuuvw", "vuwuuuwv"):
                        arg0 = self._get_jni_arg(ql, variant, 0) & 0xFFFFFFFF
                        arg1 = self._get_jni_arg(ql, variant, 1) if mname in ("vuwuuuvv", "vuwuuuwv") else 0
                        arg2 = self._get_jni_arg(ql, variant, 2) if mname == "vuwuuuwv" else 0
                        if arg1 in self.integer_objects:
                            arg1_val = self.integer_objects[arg1]
                        elif arg1 in self.jni_strings:
                            arg1_val = self.jni_strings[arg1]["text"]
                        elif arg1 in self.intent_objects:
                            arg1_val = f"Intent({self.intent_objects[arg1]})"
                        else:
                            arg1_val = hex(arg1)
                        arg2_val = self.jni_strings[arg2]["text"] if arg2 in self.jni_strings else hex(arg2)

                        if mname == "vuwuuuwv":
                            if arg0 in (20, 50):
                                self.shared_prefs_store[str(arg1_val)] = str(arg2_val)
                                ql.arch.regs.x0 = self._make_integer_object(1)
                                return
                            elif arg0 in (39, 40):
                                ql.arch.regs.x0 = self._make_list_object([])
                                return
                            ql.arch.regs.x0 = 0
                            return

                        if arg0 == 16:
                            ql.arch.regs.x0 = 0x88880003
                            return
                        elif arg0 == 17:
                            val = self.shared_prefs_store.get(str(arg1_val), "")
                            ql.arch.regs.x0 = self._make_jni_string(val)
                            return
                        elif arg0 in (18, 19):
                            ql.arch.regs.x0 = self._make_boolean_object(True)
                            return
                        elif arg0 == 21:
                            ql.arch.regs.x0 = self._make_list_object([
                                "Virtual", "certify_hall", "gpio-keys", "hall", "pmic_pwrkey",
                                "pmic_resin", "sec_e-pen", "sec_touchpad", "sec_touchscreen",
                            ])
                            return
                        elif arg0 == 23:
                            ql.arch.regs.x0 = self._make_list_object(S22_171_LIBS)
                            return
                        elif arg0 == 26:
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        elif arg0 == 35:
                            ql.arch.regs.x0 = self._make_list_object([
                                "E304,0e:fc:18:08:c9:fc", "2.4hz ,0e:fc:18:08:c9:fd",
                            ])
                            return
                        elif arg0 == 36:
                            ql.arch.regs.x0 = self._make_jni_string(
                                "com.android.settings,com.sec.android.app.launcher,com.sec.android.gallery3d"
                            )
                            return
                        elif arg0 == 37:
                            ql.arch.regs.x0 = self._make_jni_string(self._profile_meta["apk_base_path"])
                            return
                        elif arg0 == 38:
                            ql.arch.regs.x0 = self._make_jni_string("com.shopee.vn")
                            return
                        elif arg0 == 41:
                            ql.arch.regs.x0 = self._make_jni_string("Adreno (TM) 730")
                            return
                        elif arg0 == 42:
                            ql.arch.regs.x0 = self._make_list_object([
                                "com.google.android.tts", "com.samsung.android.honeyboard",
                            ])
                            return
                        elif arg0 == 46:
                            ql.arch.regs.x0 = self._make_jni_string("1")
                            return
                        elif arg0 in (47, 73, 76, 78):
                            ql.arch.regs.x0 = 0
                            return
                        elif arg0 == 48:
                            ql.arch.regs.x0 = self._make_list_object([])
                            return
                        elif arg0 == 49:
                            ql.arch.regs.x0 = self._make_list_object(["Multiclient2"])
                            return
                        elif arg0 == 51:
                            pkg_str = str(arg1_val)
                            ql.arch.regs.x0 = self._make_jni_string(S22_CB51_MAP.get(pkg_str, ""))
                            return
                        elif arg0 == 74:
                            ql.arch.regs.x0 = self._make_jni_string(getattr(self, "device_token", ""))
                            return
                        elif arg0 == 75:
                            ql.arch.regs.x0 = self._make_jni_string(self.spc_f)
                            return
                        elif arg0 == 80:
                            ql.arch.regs.x0 = self._make_jni_string("0")
                            return
                        elif arg0 == 4140:
                            ql.arch.regs.x0 = self._make_jni_string("")
                            return
                        ql.arch.regs.x0 = self._make_jni_string("")
                        return
                    ql.arch.regs.x0 = 0

                return _hook

            for idx, var in ((114, "dot"), (115, "V"), (116, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallStaticObj_s22exact_{var}", make_s22_exact_static_obj_hook(var)),
                )

    class S22Native6500QilingSigner(S22ExactTraceReplaySigner):
        """Loads `libshpssdk_s22_live.so` (SDK 6500, JNI_OnLoad=0x32E7A4, AES_GCM=0x73C3C) inside Qiling ARM64."""

        def __init__(self, **kwargs):
            kwargs.setdefault("so_path", str(resolved_assets / "libshpssdk_s22_live.so"))
            super().__init__(**kwargs)

        def _run_jni_onload(self):
            self.jni_onload_addr = self.base_addr + 0x32E7A4
            return super()._run_jni_onload()

        def _sync_s22_meta(self):
            if hasattr(self, "_profile_meta") and isinstance(self._profile_meta, dict):
                base_dir = "/data/app/~~rxXifx3UiCdgNGEsBXgeUA==/com.shopee.vn-kMSxTPeVHQGOTUP_nhZcsg=="
                self._profile_meta["apk_base_path"] = f"{base_dir}/base.apk"
                self._profile_meta["apk_lib_dir"] = f"{base_dir}/lib/arm64"
                self._profile_meta["install_ts_ms"] = 1795214760586
                self._profile_meta["install_ts_sec"] = 1795214760
                self._profile_meta["update_ts_ms"] = 1795719651939
                self._profile_meta["update_ts_sec"] = 1795719651
                self._profile_meta["apk_size"] = 74792536

        def set_profile(self, profile_name: str, profile_base_dir: str | None = None):
            super().set_profile(profile_name, profile_base_dir=profile_base_dir)
            self._sync_s22_meta()
            self.clean_sysprops = self._build_sysprops_for_mode()
            if hasattr(self, "vfs_files") and isinstance(self.vfs_files, dict) and self.vfs_files:
                self.refresh_vfs()

        def _build_sysprops_for_mode(self) -> dict:
            self._sync_s22_meta()
            sp = super()._build_sysprops_for_mode()
            sp.update({
                "ro.build.id": "BP2A.250605.031.A3",
                "ro.build.date.utc": "1786621068",
                "ro.build.version.release": "16",
                "ro.build.version.sdk": "36",
                "ro.build.version.incremental": "S908U1UESAGZH3",
                "ro.build.version.security_patch": "2026-08-05",
                "ro.build.display.id": "BP2A.250605.031.A3.S908U1UESAGZH3",
                "ro.build.fingerprint": "samsung/b0quew/b0q:16/BP2A.250605.031.A3/S908U1UESAGZH3:user/release-keys",
                "ro.system.build.fingerprint": "samsung/b0quew/b0q:16/BP2A.250605.031.A3/S908U1UESAGZH3:user/release-keys",
                "ro.vendor.build.fingerprint": "samsung/b0quew/b0q:16/BP2A.250605.031.A3/S908U1UESAGZH3:user/release-keys",
                "ro.bootimage.build.fingerprint": "samsung/b0quew/b0q:16/BP2A.250605.031.A3/S908U1UESAGZH3:user/release-keys",
                "ro.bootloader": "S908U1UESAGZH3",
                "ro.boot.bootloader": "S908U1UESAGZH3",
                "dalvik.vm.isa.arm64.variant": "kryo300",
                "dalvik.vm.isa.arm.variant": "cortex-a75",
            })
            sp.pop("ro.serialno", None)
            sp.pop("ro.boot.serialno", None)
            return sp

        def refresh_vfs(self):
            self._sync_s22_meta()
            Exp10AAblationSigner.refresh_vfs(self)
            for vfs_path, fname in (
                ("/proc/cpuinfo", "s22_real_cpuinfo.txt"),
                ("/proc/meminfo", "s22_real_meminfo.txt"),
                ("/proc/version", "s22_real_version.txt"),
            ):
                fpath = resolved_assets / fname
                if fpath.is_file():
                    self.vfs_files[vfs_path] = fpath.read_bytes()

            apk_base = self._profile_meta["apk_base_path"]
            lib_dir = self._profile_meta["apk_lib_dir"]
            pid = self._profile_meta["session_pid"]
            maps_str = (
                "12c00000-52c00000 rw-p 00000000 00:00 0                                  [anon:dalvik-main space (region space)]\n"
                "6f800000-6fa80000 rw-p 00000000 fe:01 102941                             /data/dalvik-cache/arm64/system@framework@boot.art\n"
                f"555555554000-555555a90000 r-xp 00000000 fe:01 83963                      {lib_dir}/libshpssdk.so\n"
                f"555555a90000-555555ac0000 r--p 0053b000 fe:01 83963                      {lib_dir}/libshpssdk.so\n"
                f"555555ac0000-555555ad5000 rw-p 0056b000 fe:01 83963                      {lib_dir}/libshpssdk.so\n"
                f"7a11200000-7a1a800000 r--p 00000000 fe:01 82771                          {apk_base}\n"
                "7b40000000-7b40180000 r-xp 00000000 fe:00 2145                           /apex/com.android.runtime/lib64/bionic/libc.so\n"
                "7b42000000-7b42750000 r-xp 00000000 fe:00 1890                           /apex/com.android.art/lib64/libart.so\n"
                "7ffff00000-7ffff21000 rw-p 00000000 00:00 0                              [stack]\n"
            ).encode()
            self.vfs_files["/proc/self/maps"] = maps_str
            self.vfs_files[f"/proc/{pid}/maps"] = maps_str

        def _get_device_id_for_path(self, path: str) -> int:
            p = (path or "").rstrip("/") or "/"
            if p == "/proc" or p.startswith("/proc/"):
                return 0x16
            if p == "/sys" or p.startswith("/sys/"):
                return 0x17
            if p == "/dev" or p.startswith("/dev/"):
                return 0x13
            if (
                p.startswith("/data")
                or p.startswith("/storage")
                or p.startswith("/sdcard")
                or "com.shopee.vn" in p
                or p.endswith("base.apk")
                or p.endswith("libshpssdk.so")
            ):
                return 0xFD33
            return 0xFD00

        def _write_path_stat_buf(self, stat_buf: int, path: str, size_override: int | None = None):
            norm = (path or "").rstrip("/") or "/"
            if norm == "/system/build.prop":
                size_override = 11221
            super()._write_path_stat_buf(stat_buf, path, size_override=size_override)
            if norm.endswith("base.apk") and stat_buf > 0x1000:
                self.ql.mem.write(stat_buf + 8, struct.pack("<Q", 82771))

        def _write_path_statx_buf(self, buf_ptr: int, path: str):
            super()._write_path_statx_buf(buf_ptr, path)
            norm = (path or "").rstrip("/") or "/"
            if norm.endswith("base.apk") and buf_ptr > 0x1000:
                self.ql.mem.write(buf_ptr + 32, struct.pack("<Q", 82771))

        def _setup_libc_mocks(self):
            super()._setup_libc_mocks()

            def mock_uname_s22(ql):
                buf_ptr = ql.arch.regs.x0
                self.jni_call_trace["uname_called"] += 1
                if buf_ptr > 0x1000:
                    fields = [
                        b"Linux",
                        b"localhost",
                        b"5.10.236-android12-9-31998796-abS908U1UESAGZH3",
                        b"#1 SMP PREEMPT Thu Aug 13 11:36:23 UTC 2026",
                        b"aarch64",
                        b"(none)",
                    ]
                    out = bytearray(65 * len(fields))
                    for i, f in enumerate(fields):
                        raw = f[:64] + b"\x00"
                        out[i * 65 : i * 65 + len(raw)] = raw
                    ql.mem.write(buf_ptr, bytes(out))
                ql.arch.regs.x0 = 0

            orig_syscall = self.libc_mocks.get("syscall")

            def mock_syscall_s22(ql):
                sysno = int(ql.arch.regs.x0)
                if sysno == 160:
                    ql.arch.regs.x0 = ql.arch.regs.x1
                    mock_uname_s22(ql)
                    return
                if orig_syscall:
                    return orig_syscall(ql)

            self.libc_mocks["uname"] = mock_uname_s22
            self.libc_mocks["syscall"] = mock_syscall_s22

        def _setup_jni_vtable(self):
            super()._setup_jni_vtable()

            def _get_field_info(fid: int):
                if fid in getattr(self, "field_name_map", {}):
                    info = self.field_name_map[fid]
                    if len(info) == 2:
                        return "InstanceField", info[0], info[1]
                    return info[0], info[1], info[2]
                if fid in getattr(self, "static_field_map", {}):
                    return self.static_field_map[fid]
                return "?", "?", "?"

            def hook_get_int_field_s22(ql):
                fid = ql.arch.regs.x2
                _, fname, _ = _get_field_info(fid)
                if self.current_mock_obj and fname and hasattr(self.current_mock_obj, fname):
                    val = getattr(self.current_mock_obj, fname, 0)
                elif fname in ("widthPixels", "x"):
                    val = 1080
                elif fname in ("heightPixels", "y"):
                    val = 2316
                elif fname == "densityDpi":
                    val = 450
                elif fname in ("SDK_INT", "sdk_int", "targetSdkVersion", "minSdkVersion"):
                    val = 36
                elif fname == "flags":
                    val = 0x208044
                elif fname == "uid":
                    val = self._profile_meta["app_uid"]
                elif fname == "versionCode":
                    val = 38640
                elif fname in ("status", "health"):
                    val = 2
                elif fname == "level":
                    val = 78
                elif fname == "scale":
                    val = 100
                elif fname == "temperature":
                    val = 295
                elif fname == "voltage":
                    val = 3850
                elif fname in ("type", "orientation", "rotation"):
                    val = 1
                else:
                    val = 0
                ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF

            self.ql.mem.write_ptr(
                self.env_vtable + (100 * 8),
                self._make_trampoline("GetIntField_s22_6500", hook_get_int_field_s22),
            )

            def hook_get_long_field_s22(ql):
                fid = ql.arch.regs.x2
                _, fname, _ = _get_field_info(fid)
                if fname == "totalMem":
                    val = 12 * 1024**3
                elif fname in ("availMem", "freeMem"):
                    val = 5 * 1024**3 + 312 * 1024**2
                elif fname == "threshold":
                    val = 256 * 1024**2
                elif fname == "firstInstallTime":
                    val = 1795214760586
                elif fname == "lastUpdateTime":
                    val = 1795214760586 + 504891353
                else:
                    val = 1795214760586
                ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF

            self.ql.mem.write_ptr(
                self.env_vtable + (101 * 8),
                self._make_trampoline("GetLongField_s22_6500", hook_get_long_field_s22),
            )

            def make_call_long_s22(variant: str):
                def _hook(ql):
                    minfo = self.method_map.get(ql.arch.regs.x2, ("?", "?", "?"))
                    _, mname, _ = minfo
                    arg0 = self._get_jni_arg(ql, variant, 0)
                    if mname == "getLongProperty":
                        prop_id = int(arg0 & 0xFFFFFFFF)
                        prop_map = {1: 3820000, 2: -340000, 3: -315000, 4: 78, 5: 14800000000, 6: 3}
                        val = prop_map.get(prop_id, 78)
                    elif mname in ("getTotalBytes", "getTotalSpace", "getBlockCountLong"):
                        val = self._profile_meta["total_blocks"] * 4096 if "BlockCount" not in mname else self._profile_meta["total_blocks"]
                    elif mname in ("getAvailableBytes", "getFreeBytes", "getUsableSpace", "getFreeSpace", "getAvailableBlocksLong", "getFreeBlocksLong"):
                        val = self._profile_meta["free_blocks"] * 4096 if "Blocks" not in mname else self._profile_meta["free_blocks"]
                    elif mname == "getBlockSizeLong":
                        val = 4096
                    elif mname == "length":
                        val = 74792536
                    elif mname == "lastModified":
                        val = 1795719642000
                    else:
                        val = 38640
                    ql.arch.regs.x0 = val & 0xFFFFFFFFFFFFFFFF
                return _hook

            for idx, var in ((52, "dot"), (53, "V"), (54, "A")):
                self.ql.mem.write_ptr(
                    self.env_vtable + (idx * 8),
                    self._make_trampoline(f"CallLong_s22_6500_{var}", make_call_long_s22(var)),
                )

            def hook_get_static_int_field_s22(ql):
                fid = ql.arch.regs.x2
                _, fname, _ = _get_field_info(fid)
                if fname == "wvvvuuwu":
                    val = 493
                elif fname == "wvvvvuuw":
                    val = 11
                elif fname in ("SDK_INT", "sdk_int"):
                    val = 36
                elif fname == "PREVIEW_SDK_INT":
                    val = 0
                else:
                    val = 1
                ql.arch.regs.x0 = val

            self.ql.mem.write_ptr(
                self.env_vtable + (150 * 8),
                self._make_trampoline("GetStaticIntField_s22_6500", hook_get_static_int_field_s22),
            )

        def attach_aes_hook(self):
            def _rewrite_333_337(raw_zlib: bytes, replacements: dict[int, str]) -> bytes:
                try:
                    decomp = zlib.decompress(raw_zlib)
                except Exception:
                    return raw_zlib
                entries = []
                pos = 0
                while pos + 8 <= len(decomp):
                    tag, length = struct.unpack_from("<II", decomp, pos)
                    if tag > 20000 or length > len(decomp) - (pos + 8):
                        return raw_zlib
                    pos += 8
                    val = decomp[pos : pos + length]
                    pos += length
                    entries.append((tag, length, val))
                if pos != len(decomp) or not entries:
                    return raw_zlib
                xor_key = [0, 0, 0, 0]
                for tag, length, val in entries:
                    if tag == 119 and length >= 4:
                        xor_key = [val[i] ^ b"1001"[i] for i in range(4)]
                        break
                chunks = []
                for tag, length, val in entries:
                    if tag in replacements:
                        new_b = replacements[tag].encode("utf-8")
                        enc_v = bytes(b ^ xor_key[i % 4] for i, b in enumerate(new_b)) + b"\x00"
                        chunks.append(struct.pack("<II", tag, len(enc_v)) + enc_v)
                    else:
                        chunks.append(struct.pack("<II", tag, length) + val)
                return zlib.compress(b"".join(chunks))

            def hook_aes_s22(ql):
                ptr = ql.arch.regs.x0
                size = int(ql.arch.regs.x1)
                if size > 100 and ptr > 0x1000:
                    try:
                        raw = bytes(ql.mem.read(ptr, size))
                        if len(raw) >= 2 and raw[0] == 0x78:
                            raw = _rewrite_333_337(raw, {333: "0", 335: "0", 336: "0", 337: "34,"})
                            new_ptr = self.curr_heap
                            self.curr_heap += (len(raw) + 63) & ~15
                            ql.mem.write(new_ptr, raw)
                            ql.arch.regs.x0 = new_ptr
                            ql.arch.regs.x1 = len(raw)
                            self.last_zlib_buf = raw
                    except Exception:
                        pass

            self.ql.hook_address(hook_aes_s22, self.base_addr + 0x73C3C)

    bundle = (Exp9UnifiedLiveSigner, Exp10AAblationSigner, S22ExactTraceReplaySigner, S22Native6500QilingSigner)
    _CACHED_SIGNER_BUNDLES[cache_key] = bundle
    return bundle
