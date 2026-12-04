"""Shopee Video publish caption builder with empirical title/description cleaning, multi-product A4 rule, and <=150-char safe budget."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

MAX_SHOPEE_CAPTION_LENGTH = 150
DEFAULT_CAPTION_TEMPLATE = "{product_name} — xem ngay giỏ hàng góc trái {hashtags}"
DEFAULT_HASHTAGS = "#shopeevideo #review #sanphamhay"

_HASHTAG_SPLIT_RE = re.compile(r"[\s,;]+")
_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{2,}")
_KNOWN_PLACEHOLDER_RE = re.compile(
    r"\{\s*(?:product_title|product_name|video_caption|video_desc|hashtags)\s*\}",
    re.IGNORECASE,
)
_DANGLING_PREFIX_RE = re.compile(r"^[\s\-—–|:•·,.;/\\!~+*]+")
_DANGLING_SUFFIX_RE = re.compile(r"[\s\-—–|:•·,;/\\~+*]+$")
_DOUBLE_DASH_RE = re.compile(r"\s*[—–]\s*[—–]\s*")
_REPEAT_SEP_RE = re.compile(r"(?:\s*[|,;/\\]\s*){2,}")

# Emoji, object-replacement (U+FFFC), zero-width & decorative symbol ranges observed in 1,001 live Shopee titles
_DECORATIVE_RE = re.compile(
    r"[\uFFFC\u200B-\u200F\uFE0E\uFE0F\u2060\u2600-\u27BF\U0001F300-\U0001FAFF❈★☆✦✧❤♡♥♦♣♠♪♫🔥💥⚡✨✅✔⭐👉👇🛒🎁💯]+"
)

# Bracketed promo/shop/size/icon prefixes & notes (`[...]`, `【...】`, `(...)`, plus unclosed trailing stubs)
_BRACKET_BLOCK_RE = re.compile(r"\[[^\]]*\]|【[^】]*】|「[^」]*」|『[^』]*』|《[^》]*》|\([^)]*\)")
_UNCLOSED_BRACKET_RE = re.compile(r"(?:\[[^\]]*|【[^】]*|\([^)]*)$")
_STRAY_BRACKETS_RE = re.compile(r"[\[\]【】「」『』《》()]")

# URLs, #hashtags, @mentions
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_INLINE_HASHTAG_RE = re.compile(r"#[^\s#,;!?]+")
_INLINE_MENTION_RE = re.compile(r"@[\w.\-]+")

# Empirical Shopee promo / shipping / warranty / shop filler tags
_SHOPEE_PROMO_RE = re.compile(
    r"(?iu)(?<!\w)("
    r"freeship(?:\s*xtra)?|free\s*ship|miễn\s*phí\s*(?:ship|vận\s*chuyển)"
    r"|hỏa\s*tốc(?:\s*2h)?|ship\s*hỏa\s*tốc|giao\s*(?:hàng\s*)?nhanh(?:\s*2h)?"
    r"|hàng\s*(?:có\s*)?sẵn|sẵn\s*(?:hàng|kho)|có\s*sẵn"
    r"|chính\s*hãng(?:\s*100%)?|auth(?:entic)?|loại\s*1|cao\s*cấp\s*loại\s*1"
    r"|giá\s*(?:rẻ|sốc|tốt|hủy\s*diệt|tại\s*xưởng|tận\s*gốc|hời)"
    r"|flash\s*sale|siêu\s*sale|siêu\s*rẻ|sale\s*(?:sốc|khủng|off|\d+%)?"
    r"|hot\s*trend|best\s*seller|bestseller|xả\s*kho|thanh\s*lý"
    r"|voucher\s*(?:xtra|\d+k|\d+%)?|hoàn\s*xu|full\s*box|nguyên\s*seal"
    r"|bảo\s*hành\s*\d+\s*(?:tháng|năm)|bh\s*\d+\s*(?:t|th|tháng|năm)"
    r"|lỗi\s*1\s*đổi\s*1|1\s*đổi\s*1|đổi\s*trả\s*\d+\s*ngày"
    r"|official\s*store|flagship\s*store|chính\s*thức"
    r")(?!\w)"
)

# Size / weight / color-variant spam commonly stuffed into Shopee titles
_SHOPEE_SIZE_SPAM_RE = re.compile(
    r"(?iu)(?<!\w)("
    r"đủ\s*size(?:\s*[xsml0-9\-–~/,]+)?"
    r"|free\s*size|freesize|big\s*size|bigsize"
    r"|size\s*(?:[xsml]{1,3}|\d{1,2})(?:\s*[-–~/,]\s*(?:[xsml]{1,3}|\d{1,2}))*"
    r"|(?:từ\s*)?\d{2}\s*[-–~]\s*\d{2,3}\s*(?:kg|ký)"
    r"|(?:đủ|nhiều|\d+)\s*màu"
    r")(?!\w)"
)

# Trailing truncated word stub from Shopee's 120/255-char cutoff (e.g. `, sẵ....` or ` ch...`)
_TRUNCATED_TAIL_RE = re.compile(r"(?:[,\s]+[^\s,]{1,12})?\.{2,}\s*$|[…]+$")

# SKU / warehouse code token pattern (filtered against spec whitelist below)
_SKU_TOKEN_RE = re.compile(
    r"^(?:(?:ms|ma|mã|sp|sku|code|no\.?)[-_.#]?)?[a-zA-Z]{1,4}[-_.]?\d{2,6}[a-zA-Z]?$"
)
_SPEC_UNIT_RE = re.compile(
    r"(?i)^\d+(?:[.,]\d+)?(?:ml|l|g|gr|kg|cm|mm|m|w|mah|gb|tb|mb|hz|v|a|p|k|inch|in|oz|nm|rpm)$"
)
_SPEC_WHITELIST: frozenset[str] = frozenset(
    {
        "SPF15",
        "SPF30",
        "SPF35",
        "SPF40",
        "SPF50",
        "SPF50+",
        "PA+",
        "PA++",
        "PA+++",
        "PA++++",
        "UV400",
        "IP54",
        "IP55",
        "IP65",
        "IP66",
        "IP67",
        "IP68",
        "IPX4",
        "IPX5",
        "IPX7",
        "IPX8",
        "3G",
        "4G",
        "5G",
        "2K",
        "4K",
        "8K",
        "HD",
        "FHD",
        "QHD",
        "UHD",
        "LED",
        "OLED",
        "RGB",
        "USB",
        "USB2",
        "USB3",
        "BHA",
        "AHA",
        "PHA",
        "B3",
        "B5",
        "B6",
        "B12",
        "D3",
        "K2",
        "C10",
        "C15",
        "C20",
        "304",
        "316",
        "TWS",
        "ANC",
        "ENC",
        "PRO",
        "MAX",
        "MINI",
        "PLUS",
        "ULTRA",
        "V2",
        "V3",
        "720P",
        "1080P",
        "1440P",
        "2160P",
    }
)

# TikTok CTA / platform noise phrases found in 64.2% of live EC video captions
_TIKTOK_NOISE_RE = re.compile(
    r"(?iu)(?<!\w)("
    r"follow\s*(?:kênh|mình|em|shop|ngay)?"
    r"|thả\s*tim|bấm\s*tim|tym\s*nhé"
    r"|(?:ấn|bấm|nhấn|click)\s*(?:vào\s*)?giỏ(?:\s*hàng)?(?:\s*vàng)?(?:\s*(?:góc\s*trái|bên\s*dưới))?(?:\s*(?:nha|nhé))?"
    r"|mua\s*(?:ngay\s*)?(?:ở|tại)\s*giỏ\s*vàng"
    r"|giỏ\s*vàng(?:\s*góc\s*trái)?"
    r"|link\s*(?:mua\s*)?(?:ở|tại|dưới)?\s*(?:bio|tiểu\s*sử|phần\s*bình\s*luận|cmt|comment)"
    r"|tiktok\s*shop|tiktok|fyp|xuhuong|xu\s*hướng|foryou|for\s*you|learnontiktok|viral"
    r")(?!\w)"
)


def normalize_whitespace(text: str) -> str:
    """Collapse irregular whitespace/newlines into clean single-line spacing."""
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
    cleaned = _REPEAT_SEP_RE.sub(", ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = _DANGLING_PREFIX_RE.sub("", cleaned)
    cleaned = _DANGLING_SUFFIX_RE.sub("", cleaned)
    return normalize_whitespace(cleaned)


def _strip_sku_tokens(text: str) -> str:
    tokens = text.split(" ")
    kept: list[str] = []
    for tok in tokens:
        raw_core = tok.strip(",.;:!?-—–|/")
        if not raw_core:
            continue
        upper = raw_core.upper()
        if upper in _SPEC_WHITELIST or _SPEC_UNIT_RE.match(raw_core):
            kept.append(tok)
            continue
        # Only drop tokens that look like warehouse/SKU codes (contain both letters and >=2 digits)
        if _SKU_TOKEN_RE.match(raw_core) and any(c.isalpha() for c in raw_core) and sum(c.isdigit() for c in raw_core) >= 2:
            continue
        kept.append(tok)
    return " ".join(kept)


def clean_product_title(raw: str, *, shop_name: str = "") -> str:
    """Clean Shopee/TikTok product title by stripping brackets, fancy math fonts, emojis, promo tags, size spam, shop names, and SKU codes."""
    if not raw or not str(raw).strip():
        return ""
    # 1. Unicode NFKC converts math bold `[ 𝐌𝐓𝐌 𝐒𝐓𝐎𝐑𝐄 ]` -> `[ MTM STORE ]`
    text = unicodedata.normalize("NFKC", str(raw))
    text = _URL_RE.sub(" ", text)
    text = _DECORATIVE_RE.sub(" ", text)
    text = _BRACKET_BLOCK_RE.sub(" ", text)
    text = _UNCLOSED_BRACKET_RE.sub(" ", text)
    text = _STRAY_BRACKETS_RE.sub(" ", text)
    text = _TRUNCATED_TAIL_RE.sub("", text)

    basic_fallback = _strip_dangling_separators(text)

    # 2. Strip explicit shop_name when meaningful (>= 3 chars)
    clean_shop = normalize_whitespace(unicodedata.normalize("NFKC", shop_name or ""))
    if len(clean_shop) >= 3:
        text = re.sub(re.escape(clean_shop), " ", text, flags=re.IGNORECASE)

    # 3. Strip promo tags, size/weight/color spam, and SKU tokens (preserving whitelisted specs)
    text = _SHOPEE_PROMO_RE.sub(" ", text)
    text = _SHOPEE_SIZE_SPAM_RE.sub(" ", text)
    text = _strip_sku_tokens(text)

    cleaned = _strip_dangling_separators(text)
    if len(cleaned) < 4 and basic_fallback:
        return basic_fallback
    return cleaned


def clean_video_description(
    raw: str,
    *,
    channel_handle: str = "",
    channel_name: str = "",
) -> str:
    """Clean TikTok video description by stripping #hashtags, @mentions, URLs, emojis, brackets, channel identity, and TikTok CTA spam."""
    if not raw or not str(raw).strip():
        return ""
    text = unicodedata.normalize("NFKC", str(raw))
    text = _URL_RE.sub(" ", text)
    text = _INLINE_HASHTAG_RE.sub(" ", text)
    text = _INLINE_MENTION_RE.sub(" ", text)
    text = _DECORATIVE_RE.sub(" ", text)
    text = _BRACKET_BLOCK_RE.sub(" ", text)
    text = _UNCLOSED_BRACKET_RE.sub(" ", text)
    text = _STRAY_BRACKETS_RE.sub(" ", text)

    for ident in (channel_handle, channel_name):
        clean_id = normalize_whitespace(unicodedata.normalize("NFKC", (ident or "").lstrip("@")))
        if len(clean_id) >= 3:
            text = re.sub(re.escape(clean_id), " ", text, flags=re.IGNORECASE)

    text = _TIKTOK_NOISE_RE.sub(" ", text)
    text = _TRUNCATED_TAIL_RE.sub("", text)
    return _strip_dangling_separators(text)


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
        # Reserve enough room for a readable body (>=50 chars when body is long) while keeping whole hashtags.
        min_body_room = min(len(body), max(50, max_length // 3))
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


def _select_best_product(products: Iterable[dict[str, Any]] | None) -> tuple[int, str, str]:
    """Return `(product_count, best_title, best_shop_name)` choosing highest-commission Shopee product."""
    if not products:
        return 0, "", ""
    valid: list[dict[str, Any]] = [p for p in products if isinstance(p, dict)]
    if not valid:
        return 0, "", ""

    def _rank_key(item: dict[str, Any]) -> tuple[float, int]:
        try:
            comm = float(item.get("comm_rate") or 0.0)
        except (TypeError, ValueError):
            comm = 0.0
        try:
            sold = int(item.get("sold_count") or 0)
        except (TypeError, ValueError):
            sold = 0
        return (comm, sold)

    best = max(valid, key=_rank_key)
    best_title = str(best.get("custom_name") or best.get("title") or "").strip()
    best_shop = str(best.get("shop_name") or "").strip()
    return len(valid), best_title, best_shop


def build_publish_caption(
    template: str | None = None,
    *,
    product_title: str = "",
    video_caption: str = "",
    hashtags: str | Iterable[str] | None = None,
    products: Iterable[dict[str, Any]] | None = None,
    shop_name: str = "",
    channel_handle: str = "",
    channel_name: str = "",
    max_length: int = MAX_SHOPEE_CAPTION_LENGTH,
) -> str:
    """Render a Shopee Video caption from template, applying empirical cleaners, multi-product A4 rule, and <= 150-char budget."""
    raw_template = (template or "").strip() or DEFAULT_CAPTION_TEMPLATE
    has_placeholders = bool(_KNOWN_PLACEHOLDER_RE.search(raw_template))

    prod_count, best_prod_title, best_shop_name = _select_best_product(products)
    effective_raw_prod = best_prod_title or product_title
    effective_shop = best_shop_name or shop_name

    clean_product = clean_product_title(effective_raw_prod, shop_name=effective_shop)
    clean_video = clean_video_description(
        video_caption,
        channel_handle=channel_handle,
        channel_name=channel_name,
    )
    tag_list = normalize_hashtags(hashtags)

    # Rule A4:
    # - Video with 2+ confirmed Shopee products -> prioritize cleaned TikTok video description (summarizes the whole combo/set),
    #   falling back to highest-commission cleaned Shopee product title if video description is empty.
    # - Video with 0-1 Shopee product -> use cleaned Shopee product title for {product_name}, falling back to cleaned video description.
    if prod_count >= 2:
        effective_product = clean_video if clean_video else clean_product
        effective_video = clean_video if clean_video else clean_product
    else:
        effective_product = clean_product if clean_product else clean_video
        effective_video = clean_video if clean_video else clean_product

    has_hashtags_placeholder = bool(re.search(r"\{\s*hashtags\s*\}", raw_template, re.IGNORECASE))
    has_prod_placeholder = bool(re.search(r"\{\s*(?:product_title|product_name)\s*\}", raw_template, re.IGNORECASE))
    has_vid_placeholder = bool(re.search(r"\{\s*(?:video_caption|video_desc)\s*\}", raw_template, re.IGNORECASE))

    def _render_with(prod_val: str, vid_val: str, tags_val: str) -> str:
        def _replace(match: re.Match[str]) -> str:
            key = match.group(0).strip("{}").strip().lower()
            if key in ("product_title", "product_name"):
                return prod_val
            if key in ("video_caption", "video_desc"):
                return vid_val
            if key == "hashtags":
                return tags_val
            return ""

        out = _KNOWN_PLACEHOLDER_RE.sub(_replace, raw_template)
        out = _KNOWN_PLACEHOLDER_RE.sub("", out)
        out = _strip_dangling_separators(out)
        if not has_hashtags_placeholder and tags_val and "#" not in out:
            out = f"{out} {tags_val}".strip() if out else tags_val
        return out

    # If the caller supplied a literal manual caption without placeholders, preserve it cleanly (just safe-truncate <=150).
    if not has_placeholders:
        literal = _render_with("", "", " ".join(tag_list))
        if not literal:
            literal = _strip_dangling_separators(effective_product or effective_video or " ".join(tag_list))
        result = truncate_caption_safe(literal, max_length=max_length)
        return result[:max_length].strip()

    tags_str = " ".join(tag_list)
    rendered = _render_with(effective_product, effective_video, tags_str)
    if not rendered:
        fallback = effective_product or effective_video or tags_str
        rendered = _strip_dangling_separators(fallback)

    if len(rendered) > max_length and (has_prod_placeholder or has_vid_placeholder):
        # Compute static template shell (excluding dynamic body & hashtags)
        shell_only = _render_with("", "", "")
        # Determine how much room hashtags can occupy while reserving >= 50 chars for body (or full body if shorter)
        primary_body = effective_product if has_prod_placeholder else effective_video
        min_body_room = min(len(primary_body), max(45, max_length // 3))
        max_tag_room = max(0, max_length - len(shell_only) - min_body_room - (2 if shell_only else 1))
        fitted_tags = _select_fitting_hashtags(tag_list, max_tag_room) if tag_list else ""

        empty_dynamic = _render_with("", "", fitted_tags)
        body_budget = max(0, max_length - len(empty_dynamic) - (1 if empty_dynamic else 0))

        trimmed_prod = _truncate_words(effective_product, body_budget) if has_prod_placeholder else effective_product
        trimmed_vid = _truncate_words(effective_video, body_budget) if has_vid_placeholder else effective_video
        rendered = _render_with(trimmed_prod, trimmed_vid, fitted_tags)

        # Tighten by whole words if separator characters pushed length slightly over max_length
        guard = 0
        while len(rendered) > max_length and body_budget > 6 and guard < 16:
            guard += 1
            body_budget -= max(2, len(rendered) - max_length)
            trimmed_prod = _truncate_words(effective_product, max(0, body_budget)) if has_prod_placeholder else effective_product
            trimmed_vid = _truncate_words(effective_video, max(0, body_budget)) if has_vid_placeholder else effective_video
            rendered = _render_with(trimmed_prod, trimmed_vid, fitted_tags)

    result = truncate_caption_safe(rendered, max_length=max_length)
    result = _KNOWN_PLACEHOLDER_RE.sub("", result)
    result = normalize_whitespace(result)
    if len(result) > max_length:
        result = truncate_caption_safe(result, max_length=max_length)
    return result
