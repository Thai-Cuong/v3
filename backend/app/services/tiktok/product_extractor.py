"""TikTok Shop 2-layer EC anchor product extraction & image URL normalization."""

from __future__ import annotations

import json
from typing import Any

from app.services.tiktok.parser import safe_int, str_id

PLACEHOLDER_SHOP_ICON_SUBSTR = "6805474799129724943shopify.png"
TIKTOK_OEC_IMAGE_PREFIX = "https://p16-oec-sg.ibyteimg.com/"
TIKTOK_OEC_IMAGE_SUFFIX = "~tplv-aphluv4xwc-resize-jpeg:800:800.jpeg"
MAX_PRODUCT_IMAGES = 9


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def normalize_product_image_url(raw: str) -> str:
    """Normalize TikTok Shop product image URL/URI to full 800x800 URL; reject fake cart placeholder icon."""
    if not isinstance(raw, str):
        return ""
    u = raw.strip()
    if not u or PLACEHOLDER_SHOP_ICON_SUBSTR in u.lower():
        return ""
    if u.startswith(("http://", "https://")):
        return u
    clean = u.lstrip("/")
    if not clean:
        return ""
    if "~tplv-" not in clean:
        return f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}{TIKTOK_OEC_IMAGE_SUFFIX}"
    return f"{TIKTOK_OEC_IMAGE_PREFIX}{clean}"


_normalize_product_image_url = normalize_product_image_url


def _extract_image_candidates(val: Any) -> list[str]:
    out: list[str] = []
    if isinstance(val, str):
        norm = normalize_product_image_url(val)
        if norm:
            out.append(norm)
    elif isinstance(val, dict):
        url_list = _as_list(val.get("url_list"))
        picked = ""
        for entry in url_list:
            if isinstance(entry, str):
                norm = normalize_product_image_url(entry)
                if norm:
                    picked = norm
                    break
        if not picked:
            for field_key in ("url", "uri"):
                cand = val.get(field_key)
                if isinstance(cand, str):
                    norm = normalize_product_image_url(cand)
                    if norm:
                        picked = norm
                        break
        if picked:
            out.append(picked)
    elif isinstance(val, list):
        for item in val:
            out.extend(_extract_image_candidates(item))
    return out


def _extract_images(pdata: dict[str, Any], inner: dict[str, Any]) -> list[str]:
    imgs: list[str] = []
    for key in ("img", "images", "image_urls", "cover_url", "cover"):
        val = pdata.get(key)
        if val is not None:
            imgs.extend(_extract_image_candidates(val))

    if not imgs:
        for fallback_key in ("thumbnail", "icon"):
            fb_val = inner.get(fallback_key)
            if fb_val is not None:
                imgs.extend(_extract_image_candidates(fb_val))
            if imgs:
                break

    seen: set[str] = set()
    unique: list[str] = []
    for url in imgs:
        if url not in seen:
            seen.add(url)
            unique.append(url)
            if len(unique) >= MAX_PRODUCT_IMAGES:
                break
    return unique


def _extract_category_path(pdata: dict[str, Any]) -> str:
    cats = pdata.get("categories")
    if isinstance(cats, list):
        names: list[str] = []
        for cat in cats:
            if isinstance(cat, str) and cat.strip():
                names.append(cat.strip())
            elif isinstance(cat, dict):
                nm = str(cat.get("name") or cat.get("category_name") or "").strip()
                if nm:
                    names.append(nm)
        return " > ".join(names)
    if isinstance(cats, str):
        return cats.strip()
    return ""


def unpack_ec_products(anchors: list[Any] | None) -> list[dict[str, Any]]:
    """Decode 2-layer TikTok Shop EC anchors (type 35 -> extra JSON array -> type 33 -> extra JSON object)."""
    products: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for anc in anchors or []:
        if not isinstance(anc, dict):
            continue
        extra = anc.get("extra")
        if not isinstance(extra, str) or not extra.strip().startswith("["):
            continue
        try:
            inner_list = json.loads(extra)
        except Exception:
            continue
        if not isinstance(inner_list, list):
            continue
        for inner in inner_list:
            if not isinstance(inner, dict):
                continue
            ie = inner.get("extra")
            pdata: dict[str, Any] = {}
            if isinstance(ie, str) and ie.strip().startswith("{"):
                try:
                    loaded = json.loads(ie)
                    if isinstance(loaded, dict):
                        pdata = loaded
                except Exception:
                    pdata = {}
            pid = str_id(pdata.get("product_id") or inner.get("id"))
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            images = _extract_images(pdata, inner)
            products.append(
                {
                    "product_id": pid,
                    "title": str(pdata.get("title") or inner.get("keyword") or "").strip(),
                    "anchor_keyword": str(inner.get("keyword") or pdata.get("title") or "").strip(),
                    "category_path": _extract_category_path(pdata),
                    "cover_url": images[0] if images else "",
                    "images": images,
                    "seo_url": str(pdata.get("seo_url") or f"https://shop.tiktok.com/vn/pdp/{pid}?source=anchor"),
                    "seller_id": str_id(pdata.get("seller_id")),
                    "price": safe_int(pdata.get("price"), 0),
                }
            )
    return products
