"""Layer 3 SSOT: Locked APK 3.86.40 / SDK 6500 integrity hashes & network/runtime tables."""

from __future__ import annotations

from typing import Any

# Diverse Vietnamese residential ISP IPv6 /48 pools & DNS resolvers for Tag 326
VN_ISP_NETWORKS: tuple[dict[str, Any], ...] = (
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

# 14 APK 3.86.40 / libshpssdk.so SDK 6500 Integrity Hashes (LOCKED)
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

INJECTSO_DEFAULT_LIBS: list[str] = [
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
