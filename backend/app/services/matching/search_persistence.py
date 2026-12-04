"""MatchCandidate dataclass, Shopee search response parsers, and PG upsert for Matching."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.tiktok import TiktokProduct
from app.services.matching.image_crop import (
    MAX_SHOPEE_PRODUCT_IMAGES,
    _as_dict,
    _normalize_comm_rate,
    _normalize_price_vnd,
    _safe_float,
    _safe_int,
    _str_id,
    _text_similarity,
    extract_image_recall_score,
    extract_shopee_images,
    normalize_shopee_image_url,
)


@dataclass
class MatchCandidate:
    item_id: str
    shop_id: str
    external_id: str
    title: str
    shop_name: str = ""
    is_mall: bool = False
    price_vnd: int = 0
    sold_count: int = 0
    rating_star: float = 0.0
    comm_rate: float = 0.0
    offer_link: str = ""
    image_url: str = ""
    images: list[str] = field(default_factory=list)
    image_score: float = 0.0
    text_score: float = 0.0
    confidence: float = 0.0
    source: str = "hybrid"

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "shop_id": self.shop_id,
            "external_id": self.external_id,
            "title": self.title,
            "shop_name": self.shop_name,
            "is_mall": self.is_mall,
            "price_vnd": self.price_vnd,
            "sold_count": self.sold_count,
            "rating_star": self.rating_star,
            "comm_rate": self.comm_rate,
            "offer_link": self.offer_link,
            "image_url": self.image_url,
            "images": list(self.images),
            "image_score": self.image_score,
            "text_score": self.text_score,
            "confidence": self.confidence,
            "source": self.source,
        }


@dataclass
class SearchExecutionResult:
    candidates: list[MatchCandidate] = field(default_factory=list)
    cached: bool = False
    cache_key: str = ""
    requests_made: int = 0
    cropped_size: tuple[int, int] | None = None


def parse_image_search_candidates(payload: Any) -> list[MatchCandidate]:
    raw_items = (
        payload.get("data", {}).get("items", [])
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
        else []
    )
    candidates: list[MatchCandidate] = []
    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            continue
        item_obj = _as_dict(raw.get("item_basic")) or raw
        item_id = _str_id(item_obj.get("itemid") or item_obj.get("item_id"))
        shop_id = _str_id(item_obj.get("shopid") or item_obj.get("shop_id"))
        if not item_id or not shop_id:
            continue
        recall_score = extract_image_recall_score(raw)
        img_score = recall_score if recall_score is not None else round(max(0.45, 0.96 - idx * 0.03), 4)
        img_ref = normalize_shopee_image_url(item_obj.get("image") or item_obj.get("image_url") or "")
        img_album = extract_shopee_images(item_obj, primary_url=img_ref)
        if not img_ref and img_album:
            img_ref = img_album[0]
        item_rating = _as_dict(item_obj.get("item_rating"))
        rating_val = item_rating.get("rating_star") if item_rating else item_obj.get("rating_star")
        candidates.append(
            MatchCandidate(
                item_id=item_id,
                shop_id=shop_id,
                external_id=f"{shop_id}:{item_id}",
                title=str(item_obj.get("name") or item_obj.get("title") or "").strip(),
                shop_name=str(item_obj.get("shop_name") or "").strip(),
                is_mall=bool(item_obj.get("shopee_verified") or item_obj.get("is_official_shop") or item_obj.get("is_mall")),
                price_vnd=_normalize_price_vnd(item_obj.get("price")),
                sold_count=_safe_int(item_obj.get("historical_sold") or item_obj.get("sold"), 0),
                rating_star=min(9.99, max(0.0, round(_safe_float(rating_val, 0.0), 2))),
                comm_rate=_normalize_comm_rate(item_obj.get("comm_rate")),
                offer_link=f"https://shopee.vn/product/{shop_id}/{item_id}",
                image_url=img_ref,
                images=img_album,
                image_score=img_score,
                text_score=0.0,
                confidence=img_score,
                source="image",
            )
        )
    return candidates


def parse_keyword_search_candidates(payload: Any, keyword: str) -> list[MatchCandidate]:
    data_dict = _as_dict(payload.get("data")) if isinstance(payload, dict) else {}
    results = data_dict.get("search_result") or (payload.get("search_result") if isinstance(payload, dict) else None) or []
    if not isinstance(results, list):
        results = []
    candidates: list[MatchCandidate] = []
    for idx, row in enumerate(results):
        if not isinstance(row, dict):
            continue
        info = _as_dict(row.get("item_info")) or row
        aff = _as_dict(row.get("affiliate")) or _as_dict(info.get("affiliate"))
        item_id = _str_id(info.get("item_id") or info.get("itemid"))
        shop_id = _str_id(info.get("shop_id") or info.get("shopid"))
        if not item_id or not shop_id:
            continue
        title = str(info.get("name") or info.get("title") or "").strip()
        t_score = round(min(0.95, max(_text_similarity(keyword, title), max(0.35, 0.72 - idx * 0.03))), 4)
        img_ref = normalize_shopee_image_url(info.get("image") or info.get("image_url") or "")
        img_album = extract_shopee_images(info, primary_url=img_ref)
        if not img_ref and img_album:
            img_ref = img_album[0]
        raw_price = info.get("price") or info.get("price_min") or 0
        rating_clamped = min(9.99, max(0.0, round(_safe_float(info.get("rating_star"), 0.0), 2)))
        candidates.append(
            MatchCandidate(
                item_id=item_id,
                shop_id=shop_id,
                external_id=f"{shop_id}:{item_id}",
                title=title,
                shop_name=str(info.get("shop_name") or "").strip(),
                is_mall=bool(info.get("is_mall") or info.get("is_official_shop")),
                price_vnd=_normalize_price_vnd(raw_price),
                sold_count=_safe_int(info.get("sold") or info.get("historical_sold"), 0),
                rating_star=rating_clamped,
                comm_rate=_normalize_comm_rate(aff.get("comm_rate")),
                offer_link=str(aff.get("offer_link") or f"https://shopee.vn/product/{shop_id}/{item_id}"),
                image_url=img_ref,
                images=img_album,
                image_score=0.0,
                text_score=t_score,
                confidence=t_score,
                source="text",
            )
        )
    return candidates


async def upsert_candidates_and_matches(
    session: AsyncSession,
    user: User,
    candidates: list[MatchCandidate],
    *,
    tiktok_product: TiktokProduct | None = None,
    image_index: int = 0,
    crop_box: dict[str, Any] | None = None,
) -> None:
    if not candidates:
        return
    now = datetime.now(UTC)
    async with with_tenant_tx(session, user.id):
        for cand in candidates:
            cand_images = cand.images or ([cand.image_url] if cand.image_url else [])
            base_insert = pg_insert(ShopeeProduct).values(
                user_id=user.id,
                external_id=cand.external_id,
                item_id=cand.item_id,
                shop_id=cand.shop_id,
                shop_name=cand.shop_name,
                is_mall=cand.is_mall,
                title=cand.title,
                price_vnd=cand.price_vnd,
                sold_count=cand.sold_count,
                rating_star=Decimal(str(cand.rating_star)),
                comm_rate=Decimal(str(cand.comm_rate)),
                offer_link=cand.offer_link,
                image_url=cand.image_url,
                images_json=cand_images[:MAX_SHOPEE_PRODUCT_IMAGES],
                updated_at=now,
            )
            sp_stmt = base_insert.on_conflict_do_update(
                index_elements=["user_id", "external_id"],
                set_={
                    "title": cand.title,
                    "price_vnd": cand.price_vnd,
                    "sold_count": cand.sold_count,
                    "rating_star": Decimal(str(cand.rating_star)),
                    "comm_rate": Decimal(str(cand.comm_rate)),
                    "offer_link": cand.offer_link,
                    "image_url": cand.image_url,
                    "images_json": case(
                        (
                            func.jsonb_array_length(ShopeeProduct.images_json)
                            > func.jsonb_array_length(base_insert.excluded.images_json),
                            ShopeeProduct.images_json,
                        ),
                        else_=base_insert.excluded.images_json,
                    ),
                    "updated_at": now,
                },
            ).returning(ShopeeProduct.id)
            sp_id = (await session.execute(sp_stmt)).scalar_one()

            if tiktok_product is not None:
                existing_match = (
                    await session.execute(
                        select(ProductMatch).where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id == tiktok_product.id,
                            ProductMatch.shopee_product_id == sp_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing_match is None:
                    session.add(
                        ProductMatch(
                            user_id=user.id,
                            tiktok_product_id=tiktok_product.id,
                            shopee_product_id=sp_id,
                            confidence=Decimal(str(cand.confidence)),
                            image_score=Decimal(str(cand.image_score)),
                            text_score=Decimal(str(cand.text_score)),
                            status="REVIEW",
                            source=cand.source,
                            image_index=image_index,
                            crop_box_json=crop_box,
                        )
                    )
                elif existing_match.status != "CONFIRMED":
                    existing_match.confidence = Decimal(str(cand.confidence))
                    existing_match.image_score = Decimal(str(cand.image_score))
                    existing_match.text_score = Decimal(str(cand.text_score))
                    existing_match.source = cand.source
                    existing_match.image_index = image_index
                    existing_match.crop_box_json = crop_box
                    existing_match.updated_at = now
        await session.flush()
    await session.commit()
