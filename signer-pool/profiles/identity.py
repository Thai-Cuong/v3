"""Layer 2 SSOT: Synchronized single-pass device identity for properties.json & tags_310.json.

Generates every deterministic identity field ONCE before Stage-A so that `properties.json`
passed into Qiling (`init_props`) and `tags_310.json` emitted across Stage-A rounds
(`65530`, `65535_r1`, `65535_r2`) match 100% (`ram`, `apk_rand1/2`, `wifi_list`,
`ime_list`, `storage_gb`, `gsf_id`, `model`, `fingerprint`, `serial`, `mac`, `local_ip`,
`gaid`, `spc_f`, and all 14 locked APK integrity hashes).
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import random
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .integrity_hashes import (
    INJECTSO_DEFAULT_LIBS,
    LOCKED_APK_INTEGRITY_HASH_TAGS,
    VN_ISP_NETWORKS,
)
from .templates import HARDWARE_TEMPLATES

_ALNUM_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_LOG = logging.getLogger("svs.profiles.identity")
_STORAGE_GB_RE = re.compile(r"^(\d+)\s*GB", re.IGNORECASE)

_DEFAULT_CAMERA_LIST: list[str] = [
    "0:back:12.0MP",
    "1:front:12.0MP",
    "2:back:10.0MP",
    "3:back:10.0MP",
]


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


def _parse_ram_prop(ram_str: str) -> str:
    parts = [p.strip().rstrip("B") for p in str(ram_str).split(",")]
    if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
        return f"{parts[1]}|{parts[2]}"
    return "11754823680|6124892160"


def _parse_storage_gb(rom_str: str) -> int:
    match = _STORAGE_GB_RE.match(str(rom_str).strip())
    if match:
        return int(match.group(1))
    return 256


def _parse_ime_list(keyboard_tts: str) -> list[str]:
    try:
        parsed = json.loads(keyboard_tts)
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return list(parsed)
    except Exception:
        pass
    return ["com.google.android.tts", "com.samsung.android.honeyboard"]


@dataclass(frozen=True)
class _IdentitySeedData:
    hw_key: str
    seed_id: int
    spc_f: str
    serial: str
    wlan_mac: str
    fe80_ip: str
    bssid_5g: str
    bssid_2g: str
    ssid: str
    wifi_list: list[str]
    gaid: str
    android_id: str
    gsf_id: str
    uuid_t4: str
    uuid_t91: str
    uuid_t92: str
    tag6_hex: str
    tag7_hex: str
    tag236_new_id: str
    apk_dir_218: str
    apk_dir_219: str
    lan_gw: str
    lan_net: str
    lan_ip: str
    boot_offset_ms: int
    tag326_value: str
    ime_list: list[str]
    ram: str
    storage_gb: int


@dataclass
class SynchronizedIdentity:
    """Single-pass synchronized properties + tag renderer created prior to Stage-A."""

    hw_key: str
    seed_id: int
    spc_f: str
    now_ms: int
    props: dict[str, Any]
    tags: dict[int, str]
    _seed_data: _IdentitySeedData

    def render_tags(
        self,
        base_tags: dict[int, str],
        *,
        now_ms: int | None = None,
        round_idx: int = 1,
        is_65530: bool = False,
    ) -> dict[int, str]:
        return _apply_identity_to_tags(
            base_tags=base_tags,
            seed_data=self._seed_data,
            now_ms=self.now_ms if now_ms is None else now_ms,
            round_idx=round_idx,
            is_65530=is_65530,
        )


def _build_seed_data(
    seed_id: int,
    hw_key: str,
    spc_f: str | None = None,
    profile_name: str = "",
) -> _IdentitySeedData:
    if hw_key not in HARDWARE_TEMPLATES:
        raise ValueError(f"invalid_hw_key: {hw_key}")
    hw = HARDWARE_TEMPLATES[hw_key]
    spc_f_val = (spc_f or "").strip() or generate_spc_f(seed_id, hw_key, profile_name)
    rng = random.Random(f"multi_model_76b_{hw_key}_{seed_id}")

    if hw["brand"].lower() in ("xiaomi", "oppo", "vivo", "google"):
        serial = "".join(rng.choices("0123456789abcdef", k=12))
    else:
        serial = "R5C" + "".join(rng.choices("0123456789ABCDEFGHJKLMNPQRSTUVWXYZ", k=8))

    wlan_mac = _det_mac(f"wlan_{seed_id}_{hw_key}", local_admin=True)
    fe80_ip = _mac_to_fe80(wlan_mac)
    bssid_5g = _det_mac(f"bssid_{seed_id}_{hw_key}", local_admin=False)
    bssid_2g = bssid_5g[:-1] + ("d" if bssid_5g[-1] != "d" else "e")
    ssid = f"FPT_{rng.randint(100, 999)}"
    wifi_list = [f"{ssid},{bssid_5g}", f"2.4hz ,{bssid_2g}"]

    gaid = _det_uuid(f"gaid_{seed_id}_{hw_key}")
    android_id = _det_hex(f"t5_{seed_id}_{hw_key}", 32)
    gsf_id = _det_hex(f"gsf_{seed_id}_{hw_key}", 16).upper()
    uuid_t4 = _det_uuid(f"t4_{seed_id}_{hw_key}")
    uuid_t91 = _det_uuid(f"t91_{seed_id}_{hw_key}")
    uuid_t92 = _det_uuid(f"t92_{seed_id}_{hw_key}")
    tag6_hex = _det_hex(f"t6_{seed_id}_{hw_key}", 32)
    tag7_hex = _det_hex(f"t7_{seed_id}_{hw_key}", 32)
    tag236_new_id = f"{_det_hex(f'nid1_{seed_id}', 16)}-{_det_hex(f'nid2_{seed_id}', 16)}"
    apk_dir_218 = _det_b64_dir(f"dir218_{seed_id}_{hw_key}")
    apk_dir_219 = _det_b64_dir(f"dir219_{seed_id}_{hw_key}")

    lan_octet = rng.choice((0, 1, 2, 10, 31, 100))
    lan_gw = f"192.168.{lan_octet}.1"
    lan_net = f"192.168.{lan_octet}.0/24"
    lan_ip = f"192.168.{lan_octet}.{rng.randint(10, 240)}"
    boot_offset_ms = rng.randint(180_000_000, 500_000_000)

    isp = rng.choice(VN_ISP_NETWORKS)
    v6_prefix = f"{isp['ipv6_base']}:{rng.randint(0x1000, 0x9FFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
    eui64_suffix = fe80_ip.split("::", 1)[1]
    slaac_v6 = f"{v6_prefix}:{eui64_suffix}"
    temp_v6 = (
        f"{v6_prefix}:{rng.randint(0x1000, 0xFFFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
        f":{rng.randint(0x1000, 0xFFFF):x}:{rng.randint(0x1000, 0xFFFF):x}"
    )
    dns_list = ",".join(f"/{d}" for d in (*isp["dns_v6"], *isp["dns_v4"]))
    tag326_value = (
        f'["{{InterfaceName: wlan0 LinkAddresses: [ {fe80_ip}/64,{slaac_v6}/64,{temp_v6}/64,{lan_ip}/24 ] '
        f'DnsAddresses: [ {dns_list} ] Domains: null MTU: 0 '
        f'ServerAddress: /{lan_gw} TcpBufferSizes: 2097152,4194304,16777216,2097152,4194304,8388608 '
        f'Routes: [ fe80::/64 -> :: wlan0 mtu 0,::/0 -> fe80::1 wlan0 mtu 0,'
        f'{v6_prefix}::/64 -> :: wlan0 mtu 0,{lan_net} -> 0.0.0.0 wlan0 mtu 0,'
        f'0.0.0.0/0 -> {lan_gw} wlan0 mtu 0 ]}}"]'
    )

    return _IdentitySeedData(
        hw_key=hw_key,
        seed_id=seed_id,
        spc_f=spc_f_val,
        serial=serial,
        wlan_mac=wlan_mac,
        fe80_ip=fe80_ip,
        bssid_5g=bssid_5g,
        bssid_2g=bssid_2g,
        ssid=ssid,
        wifi_list=wifi_list,
        gaid=gaid,
        android_id=android_id,
        gsf_id=gsf_id,
        uuid_t4=uuid_t4,
        uuid_t91=uuid_t91,
        uuid_t92=uuid_t92,
        tag6_hex=tag6_hex,
        tag7_hex=tag7_hex,
        tag236_new_id=tag236_new_id,
        apk_dir_218=apk_dir_218,
        apk_dir_219=apk_dir_219,
        lan_gw=lan_gw,
        lan_net=lan_net,
        lan_ip=lan_ip,
        boot_offset_ms=boot_offset_ms,
        tag326_value=tag326_value,
        ime_list=_parse_ime_list(hw["keyboard_tts"]),
        ram=_parse_ram_prop(hw["ram_str"]),
        storage_gb=_parse_storage_gb(hw["rom_str"]),
    )


def _build_synchronized_props(seed_data: _IdentitySeedData) -> dict[str, Any]:
    hw = HARDWARE_TEMPLATES[seed_data.hw_key]
    props_rng = random.Random(f"sync_props_76b_{seed_data.hw_key}_{seed_data.seed_id}")
    seed_u = int(hashlib.sha256(f"{seed_data.android_id}:{seed_data.seed_id}".encode()).hexdigest()[:16], 16)
    widevine_id = hashlib.sha256(
        f"wv:{seed_data.android_id}:{seed_data.gsf_id}:{seed_data.seed_id}".encode()
    ).hexdigest()
    play_integrity_sig = hashlib.sha256(
        f"pi:{seed_data.android_id}:{hw['model']}".encode()
    ).hexdigest()[:32]
    mmpid = _det_uuid(f"mmpid_{seed_data.seed_id}_{seed_data.hw_key}")
    firebase_id = (
        f"{_det_uuid(f'fb_{seed_data.seed_id}_{seed_data.hw_key}')}:"
        f"{_det_hex(f'fb_suf_{seed_data.seed_id}_{seed_data.hw_key}', 8)}"
    )
    install_ts = props_rng.randint(1728000000000, 1761000000000)

    return {
        "ro.product.model": hw["model"],
        "ro.product.brand": hw["brand"],
        "ro.product.manufacturer": hw["brand"],
        "ro.product.name": hw["name"],
        "ro.product.device": hw["device"],
        "ro.product.board": hw["board"],
        "ro.hardware": hw["hardware"],
        "ro.build.fingerprint": hw["fingerprint"],
        "ro.build.display.id": hw["display_id"],
        "ro.build.id": hw["build_id"],
        "ro.build.date.utc": hw["build_utc_sec"],
        "ro.build.version.release": hw["os_release"],
        "ro.build.version.sdk": hw["sdk_int"],
        "ro.build.version.incremental": hw["incremental"],
        "ro.serialno": seed_data.serial,
        "ro.boot.serialno": seed_data.serial,
        "android_id": seed_data.android_id,
        "gsf_id": seed_data.gsf_id,
        "gsf_cid": "",
        "gaid": seed_data.gaid,
        "mmpid": mmpid,
        "firebase_id": firebase_id,
        "wifi_mac": seed_data.wlan_mac,
        "mac_addr": seed_data.wlan_mac,
        "local_ip": seed_data.lan_ip,
        "widevine_id": widevine_id,
        "play_integrity_sig": play_integrity_sig,
        "soc": hw["soc_model"],
        "gl_vendor": hw["gpu_vendor"],
        "gl_renderer": hw["gpu_renderer"],
        "gl_version": hw["gl_version"],
        "gpu": f"{hw['gpu_renderer']}|{hw['gpu_vendor']}|{hw['gl_version']}",
        "screen": hw["screen_res"],
        "ram": seed_data.ram,
        "storage_gb": seed_data.storage_gb,
        "camera_list": list(_DEFAULT_CAMERA_LIST),
        "wifi_list": list(seed_data.wifi_list),
        "ime_list": list(seed_data.ime_list),
        "ime_bitmask": "2",
        "apk_rand1": seed_data.apk_dir_218,
        "apk_rand2": seed_data.apk_dir_219,
        "apk_size": props_rng.randint(146_000_000, 159_500_000),
        "install_ts": install_ts,
        "app_uid": 10250 + (seed_u % 240),
        "app_version_code": 38640,
        "app_version_name": "3.86.40",
        "sdk_ver": 6500,
        "seed_id": seed_data.seed_id,
        "hw_template": seed_data.hw_key,
        "spc_f": seed_data.spc_f,
        "battery": (
            f"5000000|{props_rng.randint(3750000, 4200000)}|"
            f"{props_rng.randint(45, 96)}|{props_rng.randint(270, 325)}|Good"
        ),
        "fps": (
            f"{props_rng.uniform(119.5, 120.0):.4f};{props_rng.uniform(119.5, 120.0):.4f};"
            f"{props_rng.uniform(119.5, 120.0):.4f};{props_rng.uniform(119.5, 120.0):.4f}"
        ),
        "collect_ms": str(props_rng.randint(115, 220)),
        "user_apps_count": str(props_rng.randint(22, 60)),
        "sys_apps_count": str(props_rng.randint(240, 310)),
    }


def _apply_identity_to_tags(
    base_tags: dict[int, str],
    seed_data: _IdentitySeedData,
    *,
    now_ms: int,
    round_idx: int = 1,
    is_65530: bool = False,
) -> dict[int, str]:
    hw = HARDWARE_TEMPLATES[seed_data.hw_key]
    tags = copy.deepcopy(base_tags)

    boot_epoch_ms = now_ms - seed_data.boot_offset_ms
    boot_epoch_sec = boot_epoch_ms // 1000
    elapsed_ms = now_ms - boot_epoch_ms
    uptime_ms = int(elapsed_ms * 0.25)

    def _set(t: int, val: str) -> None:
        if t in tags:
            tags[t] = val

    # Layer 3: Sanitize runtime context tags
    _set(28, "sec_charging")
    _set(95, "/data/user/0/com.shopee.vn/files")
    _set(109, "[]")
    _set(117, f"/data/app/~~{seed_data.apk_dir_218}/com.shopee.vn-{seed_data.apk_dir_219}/lib/arm64/libshpssdk.so")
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
            tags[256] = json.dumps({"sdf": seed_data.spc_f}, separators=(",", ":"))
        else:
            tags[256] = json.dumps({"afName": "", "mmpName": "", "sdf": seed_data.spc_f})

    # Layer 2: Per-device unique identifiers
    _set(2, seed_data.wlan_mac)
    _set(156, seed_data.wlan_mac)
    _set(296, seed_data.fe80_ip)
    _set(3, seed_data.serial)
    _set(4, seed_data.uuid_t4)
    _set(5, seed_data.android_id)
    _set(6, seed_data.tag6_hex)
    _set(7, seed_data.tag7_hex)
    _set(8, str(boot_epoch_ms))
    _set(169, str(boot_epoch_ms))
    _set(170, str(boot_epoch_sec))
    _set(220, str(boot_epoch_sec - 1))
    _set(15, seed_data.bssid_5g)
    _set(16, seed_data.ssid)
    _set(34, json.dumps(seed_data.wifi_list, separators=(",", ":")))
    _set(64, seed_data.lan_ip)
    _set(91, seed_data.uuid_t91)
    _set(92, seed_data.uuid_t92)
    _set(218, seed_data.apk_dir_218)
    _set(219, seed_data.apk_dir_219)
    _set(236, json.dumps({"at": "0", "new_id": seed_data.tag236_new_id, "vi": "0"}))
    _set(311, str(elapsed_ms))
    _set(312, str(uptime_ms))
    _set(145, json.dumps({"elapsedRealtime": str(elapsed_ms), "uptime": str(uptime_ms)}, indent=4))
    _set(326, seed_data.tag326_value)

    # Layer 1: Synchronized hardware model tags
    _set(9, hw["brand"])
    _set(52, hw["brand"])
    _set(10, hw["model"])
    _set(12, hw["os_release"])
    _set(17, hw["fingerprint"])
    _set(18, json.dumps(seed_data.ime_list, separators=(",", ":")))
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
                t41["injectso"] = {f"com.shopee.vn-{seed_data.apk_dir_219}": list(INJECTSO_DEFAULT_LIBS)}
            tags[41] = json.dumps(t41, separators=(",", ":"))
        except Exception as exc:
            _LOG.error("Failed to patch tag 41 for hw=%s seed=%s: %s", seed_data.hw_key, seed_data.seed_id, exc)
            raise ValueError(f"failed to patch tag 41: {exc}") from exc

    if 56 in tags:
        try:
            t56_obj = json.loads(tags[56])
            t14 = t56_obj[0]["T14"]
            t14["S3"] = seed_data.serial
            t14["gaid"] = seed_data.gaid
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
            _LOG.error("Failed to patch tag 56 for hw=%s seed=%s: %s", seed_data.hw_key, seed_data.seed_id, exc)
            raise ValueError(f"failed to patch tag 56: {exc}") from exc

    # Layer 3: Lock all 14 APK integrity hashes
    for locked_tag, locked_val in LOCKED_APK_INTEGRITY_HASH_TAGS.items():
        if locked_tag in tags:
            tags[locked_tag] = locked_val

    return tags


def generate_synchronized_identity(
    seed_id: int,
    hw_key: str,
    *,
    base_tags: dict[int, str] | None = None,
    spc_f: str | None = None,
    profile_name: str = "",
    now_ms: int | None = None,
    round_idx: int = 1,
    is_65530: bool = False,
) -> SynchronizedIdentity:
    """Generate synchronized `props` (properties.json) and `tags` (tags_310.json) ONCE before Stage-A."""
    ts_ms = int(time.time() * 1000) if now_ms is None else now_ms
    seed_data = _build_seed_data(
        seed_id=seed_id,
        hw_key=hw_key,
        spc_f=spc_f,
        profile_name=profile_name,
    )
    props = _build_synchronized_props(seed_data)
    tags = (
        _apply_identity_to_tags(
            base_tags=base_tags,
            seed_data=seed_data,
            now_ms=ts_ms,
            round_idx=round_idx,
            is_65530=is_65530,
        )
        if base_tags is not None
        else {}
    )
    return SynchronizedIdentity(
        hw_key=seed_data.hw_key,
        seed_id=seed_data.seed_id,
        spc_f=seed_data.spc_f,
        now_ms=ts_ms,
        props=props,
        tags=tags,
        _seed_data=seed_data,
    )


def generate_multi_model_device_tags(
    base_tags: dict[int, str],
    seed_id: int,
    hw_key: str,
    spc_f: str | None = None,
    now_ms: int | None = None,
    round_idx: int = 1,
    is_65530: bool = False,
) -> dict[int, str]:
    """Generate deterministic Layer 1/2/3 device tags backed by `generate_synchronized_identity`."""
    ident = generate_synchronized_identity(
        seed_id=seed_id,
        hw_key=hw_key,
        base_tags=base_tags,
        spc_f=spc_f,
        now_ms=now_ms,
        round_idx=round_idx,
        is_65530=is_65530,
    )
    return ident.tags
