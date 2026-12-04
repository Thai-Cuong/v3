"""TikTok handle normalization, Set-Cookie parsing, X-Bogus signature generator, and EC play URL helpers."""

from __future__ import annotations

import base64
import hashlib
import re
import time
import urllib.parse
from typing import Any

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
CURL_UA = "curl/8.4.0"

FRONTITY_RE = re.compile(
    r'<script[^>]+id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>',
    re.S | re.I,
)
UNIVERSAL_RE = re.compile(
    r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
    re.S | re.I,
)
_STRIP_PLAY_PARAMS = frozenset({"format", "source", "language", "version"})
VALID_TIKTOK_HANDLE_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def is_valid_tiktok_handle(handle: str) -> bool:
    """Return True if `handle` contains only ASCII letters, digits, dots, underscores, or hyphens."""
    return bool(handle and VALID_TIKTOK_HANDLE_RE.fullmatch(handle))


def normalize_tiktok_handle(raw: str) -> str:
    """Normalize `@handle` or full `https://www.tiktok.com/@handle/...` URL into clean handle."""
    s = raw.strip()
    if not s:
        return ""
    if "tiktok.com/" in s.lower():
        parsed = urllib.parse.urlparse(s if "://" in s else f"https://{s}")
        path = (parsed.path or "").strip("/")
        for part in path.split("/"):
            if part.startswith("@") and len(part) > 1:
                return part[1:].strip()
        if path and "/" not in path:
            return path.lstrip("@").strip()
    return s.lstrip("@").split("?")[0].split("/")[0].strip()


def extract_minimal_session_cookie(raw_cookie: str) -> str:
    """Extract only `sessionid` (or `sid_tt` if absent) for Guest-First safe fallback."""
    if not raw_cookie:
        return ""
    picked: dict[str, str] = {}
    for part in raw_cookie.replace("\r\n", ";").replace("\n", ";").split(";"):
        if "=" not in part:
            continue
        k, v = part.strip().split("=", 1)
        key = k.strip()
        val = v.strip()
        if key in ("sessionid", "sid_tt") and val:
            picked[key] = val
    if "sessionid" in picked:
        return f"sessionid={picked['sessionid']}"
    if "sid_tt" in picked:
        return f"sid_tt={picked['sid_tt']}"
    return ""


def parse_set_cookies(set_cookies: list[str]) -> dict[str, str]:
    """Parse raw `Set-Cookie` header list preserving all distinct TikTok cookies."""
    parsed: dict[str, str] = {}
    for raw in set_cookies:
        if not isinstance(raw, str):
            continue
        first_pair = raw.split(";", 1)[0].strip()
        if "=" not in first_pair:
            continue
        name, value = first_pair.split("=", 1)
        clean_name = name.strip()
        clean_value = value.strip()
        if clean_name:
            parsed[clean_name] = clean_value
    return parsed


def format_cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v)


def mask_cookie_preview(raw_cookie: str) -> str:
    if not raw_cookie.strip():
        return ""
    keys: list[str] = []
    for part in raw_cookie.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v:
                masked = f"{v[:3]}***{v[-2:]}" if len(v) > 8 else "****"
                keys.append(f"{k}={masked}")
    return "; ".join(keys[:6])


def str_id(value: Any) -> str:
    """Convert a 64-bit numeric or string ID strictly to `str` without float precision loss."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def safe_int(value: Any, default: int = 0) -> int:
    if value is None or value == "" or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class XBogusGenerator:
    """Pure-Python TikTok X-Bogus generator matching api_docs_hub/tiktok/03_creator_item_list_ec_anchor.py."""

    B64_CHARSET = "Dkdpgh4ZKsQB80/Mfvw36XI1R25-WUAlEi7NLboqYTOPuzmFjJnryx9HVGcaStCe"

    @staticmethod
    def _rc4(key: bytes, data: bytes) -> bytes:
        s_box = list(range(256))
        j = 0
        for i in range(256):
            j = (j + s_box[i] + key[i % len(key)]) & 0xFF
            s_box[i], s_box[j] = s_box[j], s_box[i]
        i = j = 0
        out = bytearray(len(data))
        for k, b in enumerate(data):
            i = (i + 1) & 0xFF
            j = (j + s_box[i]) & 0xFF
            s_box[i], s_box[j] = s_box[j], s_box[i]
            out[k] = b ^ s_box[(s_box[i] + s_box[j]) & 0xFF]
        return bytes(out)

    @classmethod
    def _custom_b64(cls, data: bytes) -> str:
        res: list[str] = []
        for i in range(0, len(data), 3):
            c = data[i : i + 3]
            n = (c[0] << 16) | ((c[1] if len(c) > 1 else 0) << 8) | (c[2] if len(c) > 2 else 0)
            res.append(cls.B64_CHARSET[(n >> 18) & 0x3F])
            res.append(cls.B64_CHARSET[(n >> 12) & 0x3F])
            res.append(cls.B64_CHARSET[(n >> 6) & 0x3F] if len(c) > 1 else "=")
            res.append(cls.B64_CHARSET[n & 0x3F] if len(c) > 2 else "=")
        return "".join(res)

    @classmethod
    def generate(cls, query_str: str, user_agent: str = DESKTOP_UA, body: str = "") -> str:
        q_md5 = hashlib.md5(hashlib.md5(query_str.encode("utf-8")).digest()).digest()
        b_md5 = hashlib.md5(hashlib.md5(body.encode("utf-8")).digest()).digest()
        u_md5 = hashlib.md5(base64.b64encode(cls._rc4(b"\x00\x01\x0e", user_agent.encode("utf-8")))).digest()
        ts, canvas = int(time.time()), 1489154074
        arr = [
            64, 0, 1, 14,
            q_md5[14], q_md5[15],
            b_md5[14], b_md5[15],
            u_md5[14], u_md5[15],
            (ts >> 24) & 0xFF, (ts >> 16) & 0xFF, (ts >> 8) & 0xFF, ts & 0xFF,
            (canvas >> 24) & 0xFF, (canvas >> 16) & 0xFF, (canvas >> 8) & 0xFF, canvas & 0xFF,
        ]
        xv = 0
        for b in arr:
            xv ^= b
        arr.append(xv)
        scr = bytes(
            [
                arr[0], arr[2], arr[4], arr[6], arr[8], arr[10], arr[12], arr[14], arr[16], arr[18],
                arr[1], arr[3], arr[5], arr[7], arr[9], arr[11], arr[13], arr[15], arr[17],
            ]
        )
        return cls._custom_b64(b"\x02\xff" + cls._rc4(b"\xff", scr))


def clean_ec_play_url(raw_url: str) -> str:
    """Strip subtitle params (`format`, `source`, `language`, `version`) from `/aweme/v1/play/` URL."""
    parsed = urllib.parse.urlparse(raw_url)
    qs = {
        k: v[0]
        for k, v in urllib.parse.parse_qs(parsed.query).items()
        if k not in _STRIP_PLAY_PARAMS and v
    }
    return f"https://www.tiktok.com/aweme/v1/play/?{urllib.parse.urlencode(qs)}"


def extract_ec_signed_play_url(video_obj: dict[str, Any]) -> str:
    """Extract direct playAddr or signed `/aweme/v1/play/?...&signaturev3=...` from TikTok video object."""
    direct = str(video_obj.get("playAddr") or video_obj.get("downloadAddr") or "").strip()
    if direct:
        return direct
    cla_info = video_obj.get("claInfo")
    if isinstance(cla_info, dict):
        captions = cla_info.get("captionInfos")
        if isinstance(captions, list):
            for cap in captions:
                if not isinstance(cap, dict):
                    continue
                url_list = cap.get("urlList")
                if not isinstance(url_list, list):
                    continue
                for candidate in url_list:
                    if isinstance(candidate, str) and "/aweme/v1/play/" in candidate and "signaturev3=" in candidate:
                        return clean_ec_play_url(candidate)
    return ""
