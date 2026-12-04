"""TLV codec & riskToken decoder for 3-Layer 76B Stage-A frames."""

from __future__ import annotations

import base64
import binascii
import struct
import zlib
from typing import Any

import config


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


def load_ground_truth_4_frames(zbin_path: str | None = None) -> list[dict[str, Any]]:
    path = zbin_path or config.load_config().s22_z_bin_path
    with open(path, "rb") as f:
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
