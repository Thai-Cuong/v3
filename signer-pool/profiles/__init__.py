"""3-Layer 76B Android device profile templates, synchronized identity, TLV codec & atomic storage."""

from __future__ import annotations

from .identity import (
    SynchronizedIdentity,
    generate_multi_model_device_tags,
    generate_spc_f,
    generate_synchronized_identity,
)
from .integrity_hashes import (
    INJECTSO_DEFAULT_LIBS,
    LOCKED_APK_INTEGRITY_HASH_TAGS,
    VN_ISP_NETWORKS,
)
from .storage import provision_device_profile, run_self_test, write_profile_atomic
from .templates import (
    HARDWARE_TEMPLATES,
    LIVE_VERIFIED_76B_HW_KEYS,
    allocate_hw_for_seed,
    list_template_summaries,
    resolve_hw_key,
)
from .tlv_codec import (
    decode_risk_token_info,
    load_ground_truth_4_frames,
    pack_inner_tlv_buffer,
    pack_tlv_65533,
    parse_inner_tlv_clean,
)

__all__ = [
    "HARDWARE_TEMPLATES",
    "INJECTSO_DEFAULT_LIBS",
    "LIVE_VERIFIED_76B_HW_KEYS",
    "LOCKED_APK_INTEGRITY_HASH_TAGS",
    "SynchronizedIdentity",
    "VN_ISP_NETWORKS",
    "allocate_hw_for_seed",
    "decode_risk_token_info",
    "generate_multi_model_device_tags",
    "generate_spc_f",
    "generate_synchronized_identity",
    "list_template_summaries",
    "load_ground_truth_4_frames",
    "pack_inner_tlv_buffer",
    "pack_tlv_65533",
    "parse_inner_tlv_clean",
    "provision_device_profile",
    "resolve_hw_key",
    "run_self_test",
    "write_profile_atomic",
]
