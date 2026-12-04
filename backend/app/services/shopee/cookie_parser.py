"""Shopee cookie parser & strict 6-key mobile whitelist builder."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

DEFAULT_APP_VER_CODE = "38527"

STRICT_MOBILE_WHITELIST_ORDER: tuple[str, ...] = (
    "SPC_U",
    "SPC_ST",
    "SPC_F",
    "SPC_CLIENTID",
    "SPC_EC",
    "csrftoken",
)


@dataclass
class ParsedCookie:
    raw: str
    web_cookie: str
    whitelist: str
    valid_syntax: bool
    spc_u: str
    csrf_token: str
    spc_f: str
    has_spc_st: bool
    whitelist_keys: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    preview: str = ""
    warnings: list[str] = field(default_factory=list)
    pairs: dict[str, str] = field(default_factory=dict)


def _clean_ascii_printable(value: str) -> str:
    return "".join(ch for ch in value if 32 <= ord(ch) <= 126).strip()


def _mask_secret(value: str) -> str:
    if len(value) <= 4:
        return "****"
    if len(value) <= 12:
        return f"{value[:2]}...{value[-2:]}"
    return f"{value[:8]}...{value[-4:]}"


def normalize_spc_u(raw_spc_u: str) -> str:
    cleaned = _clean_ascii_printable(raw_spc_u)
    return re.sub(r"\D+", "", cleaned)


def parse_shopee_cookie(raw_cookie: str) -> ParsedCookie:
    """Parse 4 cookie input formats: Cookie-Editor JSON array, wrapped JSON, flat JSON, or k=v string."""
    s = raw_cookie.strip().lstrip("\ufeff").replace("\u200b", "").strip("\"'")
    if s.lower().startswith("cookie:"):
        s = s[7:].strip()

    pairs: dict[str, str] = {}

    def _set_pair(k: str, v: str) -> None:
        ck = _clean_ascii_printable(k)
        cv = _clean_ascii_printable(v)
        if not ck or not cv or cv == "-":
            return
        pairs[ck] = cv

    parsed_json = False
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list) and arr:
                for item in arr:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("value") is not None:
                        _set_pair(item["name"], str(item["value"]))
                parsed_json = bool(pairs)
        except json.JSONDecodeError:
            parsed_json = False
    elif s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and obj:
                cookies_list = obj.get("cookies")
                if isinstance(cookies_list, list) and cookies_list:
                    for item in cookies_list:
                        if isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("value") is not None:
                            _set_pair(item["name"], str(item["value"]))
                    parsed_json = bool(pairs)
                else:
                    for k, v in obj.items():
                        if isinstance(k, str) and isinstance(v, (str, int, float)):
                            _set_pair(k, str(v))
                    parsed_json = bool(pairs)
        except json.JSONDecodeError:
            parsed_json = False

    if not parsed_json:
        normalized = s.replace("\r\n", ";").replace("\n", ";")
        for part in normalized.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            _set_pair(k, v)

    if "SPC_U" in pairs:
        norm_uid = normalize_spc_u(pairs["SPC_U"])
        if norm_uid:
            pairs["SPC_U"] = norm_uid
        else:
            del pairs["SPC_U"]

    sorted_keys = sorted(pairs.keys())
    web_str = "; ".join(f"{k}={pairs[k]}" for k in sorted_keys)

    wl_parts: list[str] = []
    wl_keys: list[str] = []
    preview_parts: list[str] = []
    for k in STRICT_MOBILE_WHITELIST_ORDER:
        v = pairs.get(k, "")
        if v:
            wl_parts.append(f"{k}={v}")
            wl_keys.append(k)
            preview_parts.append(f"{k}={v}" if k == "SPC_U" else f"{k}={_mask_secret(v)}")

    warnings: list[str] = []
    if not pairs.get("SPC_U"):
        warnings.append("Thiếu SPC_U")
    if not pairs.get("SPC_ST"):
        warnings.append("Thiếu SPC_ST (không thể đăng video)")
    if not pairs.get("csrftoken"):
        warnings.append("Thiếu csrftoken (một số thao tác web/affiliate có thể bị hạn chế)")

    return ParsedCookie(
        raw=web_str,
        web_cookie=web_str,
        whitelist="; ".join(wl_parts),
        valid_syntax=bool(pairs),
        spc_u=pairs.get("SPC_U", ""),
        csrf_token=pairs.get("csrftoken", ""),
        spc_f=pairs.get("SPC_F", ""),
        has_spc_st=bool(pairs.get("SPC_ST")),
        whitelist_keys=wl_keys,
        keys=sorted_keys,
        preview="; ".join(preview_parts),
        warnings=warnings,
        pairs=pairs,
    )


def build_whitelist_cookie(
    raw_cookie: str,
    app_ver: str = DEFAULT_APP_VER_CODE,
    include_app_meta: bool = True,
) -> str:
    """Filter raw cookie to strict 6-key mobile whitelist and optionally append shopee_app_version & language."""
    raw = raw_cookie.strip()
    if not raw:
        return ""
    parsed = parse_shopee_cookie(raw)
    cookie_str = parsed.whitelist or raw
    if not include_app_meta:
        return cookie_str
    lower = cookie_str.lower()
    if app_ver and "shopee_app_version=" not in lower:
        cookie_str += f"; shopee_app_version={app_ver}"
    if "language=" not in lower:
        cookie_str += "; language=vi"
    return cookie_str
