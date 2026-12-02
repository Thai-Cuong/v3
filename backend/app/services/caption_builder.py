"""Shopee Video publish caption builder with placeholder substitution and <=150-char safe truncation."""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_SHOPEE_CAPTION_LENGTH = 150
DEFAULT_CAPTION_TEMPLATE = "{product_title} — xem ngay giỏ hàng góc trái {hashtags}"
DEFAULT_HASHTAGS = "#shopeevideo #review #sanphamhay"

_HASHTAG_SPLIT_RE = re.compile(r"[\s,;]+")
_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{2,}")
_KNOWN_PLACEHOLDER_RE = re.compile(
    r"\{\s*(?:product_title|product_name|video_caption|video_desc|hashtags)\s*\}",
    re.IGNORECASE,
)
_DANGLING_PREFIX_RE = re.compile(r"^[\s\-—–|:•·,.;]+")
_DANGLING_SUFFIX_RE = re.compile(r"[\s\-—–|:•·,]+$")
_DOUBLE_DASH_RE = re.compile(r"\s*[—–]\s*[—–]\s*")


def normalize_whitespace(text: str) -> str:
    """Collapse irregular whitespace/newlines into clean single-line or clean spacing."""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in cleaned.split("\n")]
    compact = " ".join(line for line in lines if line)
    compact = _MULTI_SPACE_RE.sub(" ", compact).strip()
    compact = _DOUBLE_DASH_RE.sub(" — ", compact)
    compact = _MULTI_NEWLINE_RE.sub("\n", compact)
    return compact.strip()


def normalize_hashtags(raw: str | Iterable[str] | None) -> list[str]:
    """Normalize hashtags into unique `#tag` tokens preserving order."""
    if raw is None:
        return []
    raw_tokens: list[str]
    if isinstance(raw, str):
        raw_tokens = _HASHTAG_SPLIT_RE.split(raw.strip())
    else:
        raw_tokens = []
        for item in raw:
            raw_tokens.extend(_HASHTAG_SPLIT_RE.split(str(item).strip()))

    seen: set[str] = set()
    result: list[str] = []
    for token in raw_tokens:
        body = token.strip().lstrip("#").strip()
        body = re.sub(r"[^\w]", "", body, flags=re.UNICODE)
        if not body:
            continue
        tag = f"#{body}"
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            result.append(tag)
    return result


def _strip_dangling_separators(text: str) -> str:
    cleaned = normalize_whitespace(text)
    cleaned = _DANGLING_PREFIX_RE.sub("", cleaned)
    cleaned = _DANGLING_SUFFIX_RE.sub("", cleaned)
    return normalize_whitespace(cleaned)


def _truncate_words(text: str, budget: int) -> str:
    """Truncate text to <= budget characters preserving whole words whenever possible."""
    if budget <= 0:
        return ""
    cleaned = normalize_whitespace(text)
    if len(cleaned) <= budget:
        return cleaned

    tokens = cleaned.split(" ")
    kept: list[str] = []
    cur_len = 0
    for tok in tokens:
        if not tok:
            continue
        added = len(tok) if not kept else len(tok) + 1
        if cur_len + added <= budget:
            kept.append(tok)
            cur_len += added
        else:
            break

    if kept:
        candidate = _DANGLING_SUFFIX_RE.sub("", " ".join(kept)).strip()
        if candidate:
            return candidate[:budget]

    # Single token longer than budget (e.g. a 180-char word with no spaces)
    return cleaned[:budget].rstrip()


def _select_fitting_hashtags(tags: list[str], budget: int) -> str:
    """Pick as many complete `#hashtags` as fit within `budget` characters (never cut a hashtag)."""
    if budget <= 0 or not tags:
        return ""
    kept: list[str] = []
    cur_len = 0
    for tag in tags:
        added = len(tag) if not kept else len(tag) + 1
        if cur_len + added <= budget:
            kept.append(tag)
            cur_len += added
        else:
            break
    return " ".join(kept)


def truncate_caption_safe(text: str, max_length: int = MAX_SHOPEE_CAPTION_LENGTH) -> str:
    """Safely truncate an arbitrary caption to `<= max_length` keeping whole words and hashtags."""
    if max_length <= 0:
        return ""
    cleaned = normalize_whitespace(text)
    if len(cleaned) <= max_length:
        return cleaned

    # Split trailing hashtag block from main body so hashtags are never sliced mid-tag
    tokens = cleaned.split(" ")
    trailing_tags: list[str] = []
    idx = len(tokens) - 1
    while idx >= 0 and tokens[idx].startswith("#") and len(tokens[idx]) > 1:
        trailing_tags.append(tokens[idx])
        idx -= 1
    trailing_tags.reverse()

    body_tokens = tokens[: idx + 1]
    body = " ".join(body_tokens).strip()

    if trailing_tags and body:
        # Try keeping as many whole hashtags as possible while leaving room for body
        min_body_room = min(len(body), max(16, max_length // 3))
        max_tag_budget = max_length - min_body_room - 1
        fitted_tags = _select_fitting_hashtags(trailing_tags, max_tag_budget)
        if fitted_tags:
            body_budget = max_length - len(fitted_tags) - 1
            trimmed_body = _truncate_words(body, body_budget)
            if trimmed_body:
                return f"{trimmed_body} {fitted_tags}"[:max_length].strip()
        return _truncate_words(body, max_length)

    if trailing_tags and not body:
        fitted = _select_fitting_hashtags(trailing_tags, max_length)
        if fitted:
            return fitted
        return trailing_tags[0][:max_length]

    # No trailing tags: still ensure we never leave a truncated `#tag` mid-word
    trimmed = _truncate_words(cleaned, max_length)
    parts = trimmed.split(" ")
    if parts and parts[-1].startswith("#") and parts[-1] not in tokens:
        parts.pop()
        trimmed = " ".join(parts).strip()
    return trimmed[:max_length].strip()


def build_publish_caption(
    template: str | None = None,
    *,
    product_title: str = "",
    video_caption: str = "",
    hashtags: str | Iterable[str] | None = None,
    max_length: int = MAX_SHOPEE_CAPTION_LENGTH,
) -> str:
    """Render a Shopee Video caption from template, stripping all placeholders and capping at <= 150 chars."""
    raw_template = (template or "").strip() or DEFAULT_CAPTION_TEMPLATE
    clean_product = normalize_whitespace(product_title)
    clean_video = normalize_whitespace(video_caption)
    tag_list = normalize_hashtags(hashtags)
    tags_str = " ".join(tag_list)

    # Fallback: if template expects {product_title} and it is empty, use video_caption
    effective_product = clean_product if clean_product else clean_video

    has_hashtags_placeholder = bool(re.search(r"\{\s*hashtags\s*\}", raw_template, re.IGNORECASE))

    def _replace(match: re.Match[str]) -> str:
        key = match.group(0).strip("{}").strip().lower()
        if key in ("product_title", "product_name"):
            return effective_product
        if key in ("video_caption", "video_desc"):
            return clean_video
        if key == "hashtags":
            return tags_str
        return ""

    rendered = _KNOWN_PLACEHOLDER_RE.sub(_replace, raw_template)
    # Remove any accidental duplicate literal placeholders after substitution
    rendered = _KNOWN_PLACEHOLDER_RE.sub("", rendered)
    rendered = _strip_dangling_separators(rendered)

    if not has_hashtags_placeholder and tags_str and "#" not in rendered:
        rendered = f"{rendered} {tags_str}".strip() if rendered else tags_str

    if not rendered:
        fallback = effective_product or clean_video or tags_str
        rendered = _strip_dangling_separators(fallback)

    result = truncate_caption_safe(rendered, max_length=max_length)
    # Final defense: guarantee zero raw placeholders ever survive
    result = _KNOWN_PLACEHOLDER_RE.sub("", result)
    result = normalize_whitespace(result)
    if len(result) > max_length:
        result = truncate_caption_safe(result, max_length=max_length)
    return result
