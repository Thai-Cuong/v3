"""Confirm, bulk-confirm, reject, and save/replace product matches with SSOT MAX_CONFIRMED_MATCHES advisory lock."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session_factory, with_tenant_tx
from app.core.errors import AppError, ErrorCode
from app.models.auth import User
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.tiktok import TiktokProduct
from app.schemas.matching import (
    BulkConfirmMatchesRequest,
    ConfirmMatchRequest,
    MatchActionResponse,
    MatchedShopeeItem,
    RejectMatchesRequest,
    SaveProductMatchesRequest,
    SaveProductMatchesResponse,
)
from app.services.infra.activity_log import log_activity
from app.services.infra.egress_client import TunnelHubProtocol
from app.services.infra.realtime_hub import RealtimeHub
from app.services.matching.image_crop import (
    MAX_CONFIRMED_MATCHES,
    MAX_SHOPEE_PRODUCT_IMAGES,
    extract_shopee_images,
)
from app.services.matching.media_service import (
    find_tiktok_product,
    parse_matching_uuid,
    serialize_match,
)
from app.services.tiktok.crawler_service import TiktokCrawlerService

MATCH_LIMIT_ERROR_CODE = "MATCH_LIMIT_REACHED"


async def acquire_product_match_lock(
    session: AsyncSession,
    user_id: uuid.UUID,
    tiktok_product_ids: Iterable[uuid.UUID],
) -> None:
    """SSOT advisory xact lock shared across confirm, bulk-confirm, and save/replace (deterministic sorted order)."""
    for tpid in sorted({str(pid) for pid in tiktok_product_ids}):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('plan_cap:confirm_match:' || :uid || ':' || :tpid, 0))"),
            {"uid": str(user_id), "tpid": tpid},
        )


async def confirm_customer_match(
    session: AsyncSession,
    user: User,
    body: ConfirmMatchRequest,
    *,
    realtime: RealtimeHub,
    tunnel: TunnelHubProtocol,
    crawler: TiktokCrawlerService,
    auto_prepare: Any,
) -> MatchActionResponse:
    mid = parse_matching_uuid(body.match_id, "match_id")
    blocked_payload: tuple[uuid.UUID, uuid.UUID, str, int] | None = None

    async with with_tenant_tx(session, user.id):
        pm = (
            await session.execute(
                select(ProductMatch).where(ProductMatch.id == mid, ProductMatch.user_id == user.id)
            )
        ).scalar_one_or_none()
        if pm is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy cặp ghép sản phẩm.")

        await acquire_product_match_lock(session, user.id, [pm.tiktok_product_id])

        confirmed_count = int(
            (
                await session.execute(
                    select(func.count(ProductMatch.id)).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id == pm.tiktok_product_id,
                        ProductMatch.status == "CONFIRMED",
                    )
                )
            ).scalar_one()
            or 0
        )

        if pm.status != "CONFIRMED" and confirmed_count >= MAX_CONFIRMED_MATCHES:
            blocked_payload = (pm.tiktok_product_id, pm.shopee_product_id, pm.status, confirmed_count)
        else:
            old_status = pm.status
            pm.status = "CONFIRMED"
            pm.updated_at = datetime.now(UTC)
            if old_status != "CONFIRMED":
                confirmed_count += 1
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=pm.tiktok_product_id,
                    shopee_product_id=pm.shopee_product_id,
                    action="CONFIRM",
                    old_status=old_status,
                    new_status="CONFIRMED",
                    meta_json={},
                )
            )
            confirmed_tp_id = pm.tiktok_product_id
            await session.flush()

    if blocked_payload is not None:
        if session.in_transaction():
            await session.rollback()
        tp_id, sp_id, prev_status, cur_conf = blocked_payload
        # Persist audit in an independent short session after main transaction finishes
        audit_factory = get_session_factory()
        async with audit_factory() as audit_session:
            async with with_tenant_tx(audit_session, user.id):
                audit_session.add(
                    MatchAudit(
                        user_id=user.id,
                        tiktok_product_id=tp_id,
                        shopee_product_id=sp_id,
                        action="CONFIRM_BLOCKED_MAX_5",
                        old_status=prev_status,
                        new_status=prev_status,
                        meta_json={"max_matches": MAX_CONFIRMED_MATCHES, "current_confirmed": cur_conf},
                    )
                )
            await audit_session.commit()
        await log_activity(
            user.id,
            area="matching",
            level="WARNING",
            action_status="MATCH_BLOCKED",
            message=f"Bị chặn duyệt sản phẩm: mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
            response_code=409,
            realtime=realtime,
        )
        raise AppError(
            status_code=409,
            code=MATCH_LIMIT_ERROR_CODE,
            message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
            details={
                "max_matches": MAX_CONFIRMED_MATCHES,
                "current_confirmed": cur_conf,
                "tiktok_product_id": str(tp_id),
            },
        )

    await session.commit()
    await realtime.emit(user.id, "matching.updated", {"match_id": str(mid), "status": "CONFIRMED", "silent_tray": True})
    with contextlib.suppress(Exception):
        await auto_prepare.schedule_for_confirmed_products(
            user=user,
            tiktok_product_uuids=[confirmed_tp_id],
            tunnel=tunnel,
            realtime=realtime,
            crawler=crawler,
        )
    return MatchActionResponse(updated=1, confirmed_count=confirmed_count, match_ids=[str(mid)])


async def bulk_confirm_customer_matches(
    session: AsyncSession,
    user: User,
    body: BulkConfirmMatchesRequest,
    *,
    realtime: RealtimeHub,
    tunnel: TunnelHubProtocol,
    crawler: TiktokCrawlerService,
    auto_prepare: Any,
) -> MatchActionResponse:
    mids = [parse_matching_uuid(m, "match_id") for m in body.match_ids]
    confirmed_ids: list[str] = []
    confirmed_tp_uuids: list[uuid.UUID] = []
    async with with_tenant_tx(session, user.id):
        rows = list(
            (
                await session.execute(
                    select(ProductMatch).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.id.in_(mids),
                    )
                )
            )
            .scalars()
            .all()
        )
        await acquire_product_match_lock(session, user.id, [pm.tiktok_product_id for pm in rows])
        for pm in rows:
            if pm.status == "CONFIRMED":
                confirmed_ids.append(str(pm.id))
                confirmed_tp_uuids.append(pm.tiktok_product_id)
                continue
            current_confirmed = int(
                (
                    await session.execute(
                        select(func.count(ProductMatch.id)).where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.tiktok_product_id == pm.tiktok_product_id,
                            ProductMatch.status == "CONFIRMED",
                        )
                    )
                ).scalar_one()
                or 0
            )
            if current_confirmed >= MAX_CONFIRMED_MATCHES:
                raise AppError(
                    status_code=409,
                    code=MATCH_LIMIT_ERROR_CODE,
                    message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
                    details={
                        "max_matches": MAX_CONFIRMED_MATCHES,
                        "current_confirmed": current_confirmed,
                        "tiktok_product_id": str(pm.tiktok_product_id),
                    },
                )
            old_st = pm.status
            pm.status = "CONFIRMED"
            pm.updated_at = datetime.now(UTC)
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=pm.tiktok_product_id,
                    shopee_product_id=pm.shopee_product_id,
                    action="BULK_CONFIRM",
                    old_status=old_st,
                    new_status="CONFIRMED",
                    meta_json={},
                )
            )
            await session.flush()
            confirmed_ids.append(str(pm.id))
            confirmed_tp_uuids.append(pm.tiktok_product_id)
    await session.commit()
    await realtime.emit(user.id, "matching.updated", {"bulk_confirmed": len(confirmed_ids), "silent_tray": True})
    if confirmed_ids:
        await log_activity(
            user.id,
            area="matching",
            level="SUCCESS",
            action_status="MATCHED",
            message=f"Đã duyệt hàng loạt {len(confirmed_ids)} sản phẩm ghép Shopee.",
            realtime=realtime,
        )
    if confirmed_tp_uuids:
        with contextlib.suppress(Exception):
            await auto_prepare.schedule_for_confirmed_products(
                user=user,
                tiktok_product_uuids=confirmed_tp_uuids,
                tunnel=tunnel,
                realtime=realtime,
                crawler=crawler,
            )
    return MatchActionResponse(updated=len(confirmed_ids), match_ids=confirmed_ids)


async def reject_customer_matches(
    session: AsyncSession,
    user: User,
    body: RejectMatchesRequest,
    *,
    realtime: RealtimeHub,
) -> MatchActionResponse:
    mids = [parse_matching_uuid(m, "match_id") for m in body.match_ids]
    tp_ref = (body.tiktok_product_id or "").strip()
    updated_ids: list[str] = []
    affected_tp_ids: set[uuid.UUID] = set()
    target_status = "REVIEW" if body.restore else "REJECTED"
    audit_action = "RESTORE" if body.restore else "REJECT"

    async with with_tenant_tx(session, user.id):
        rows: list[ProductMatch] = []
        if tp_ref:
            tp_row: TiktokProduct | None = None
            try:
                tp_uuid = uuid.UUID(tp_ref)
                tp_row = (
                    await session.execute(
                        select(TiktokProduct).where(
                            TiktokProduct.user_id == user.id,
                            TiktokProduct.id == tp_uuid,
                        )
                    )
                ).scalar_one_or_none()
            except ValueError:
                tp_row = None
            if tp_row is None:
                tp_row = (
                    await session.execute(
                        select(TiktokProduct).where(
                            TiktokProduct.user_id == user.id,
                            TiktokProduct.product_id == tp_ref,
                        )
                    )
                ).scalar_one_or_none()
            if tp_row is not None:
                source_statuses = ("REJECTED",) if body.restore else ("REVIEW", "CONFIRMED")
                rows = list(
                    (
                        await session.execute(
                            select(ProductMatch).where(
                                ProductMatch.user_id == user.id,
                                ProductMatch.tiktok_product_id == tp_row.id,
                                ProductMatch.status.in_(source_statuses),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
        elif mids:
            rows = list(
                (
                    await session.execute(
                        select(ProductMatch).where(
                            ProductMatch.user_id == user.id,
                            ProductMatch.id.in_(mids),
                        )
                    )
                )
                .scalars()
                .all()
            )
        now = datetime.now(UTC)
        for pm in rows:
            old_st = pm.status
            if body.restore and old_st != "REJECTED":
                continue
            if not body.restore and old_st == "REJECTED":
                continue
            pm.status = target_status
            pm.updated_at = now
            affected_tp_ids.add(pm.tiktok_product_id)
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=pm.tiktok_product_id,
                    shopee_product_id=pm.shopee_product_id,
                    action=audit_action,
                    old_status=old_st,
                    new_status=target_status,
                    meta_json={},
                )
            )
            updated_ids.append(str(pm.id))
        await session.flush()

        if affected_tp_ids:
            tps = list(
                (
                    await session.execute(
                        select(TiktokProduct).where(
                            TiktokProduct.user_id == user.id,
                            TiktokProduct.id.in_(affected_tp_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for tp in tps:
                remaining_statuses = set(
                    (
                        await session.execute(
                            select(ProductMatch.status).where(
                                ProductMatch.user_id == user.id,
                                ProductMatch.tiktok_product_id == tp.id,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if "CONFIRMED" in remaining_statuses:
                    tp.auto_match_status = "CONFIRMED"
                elif "REVIEW" in remaining_statuses:
                    tp.auto_match_status = "REVIEW"
                elif "REJECTED" in remaining_statuses:
                    tp.auto_match_status = "REJECTED"
                else:
                    tp.auto_match_status = "PENDING"
                tp.updated_at = now
            await session.flush()

    await session.commit()
    await realtime.emit(
        user.id,
        "matching.updated",
        {"restored": len(updated_ids), "silent_tray": True}
        if body.restore
        else {"rejected": len(updated_ids), "silent_tray": True},
    )
    if updated_ids:
        await log_activity(
            user.id,
            area="matching",
            level="INFO",
            action_status="UPDATED",
            message=(
                f"Đã khôi phục {len(updated_ids)} gợi ý sản phẩm Shopee."
                if body.restore
                else f"Đã từ chối {len(updated_ids)} gợi ý sản phẩm Shopee."
            ),
            realtime=realtime,
        )
    return MatchActionResponse(updated=len(updated_ids), match_ids=updated_ids)


async def save_customer_product_matches(
    session: AsyncSession,
    user: User,
    product_id: str,
    body: SaveProductMatchesRequest,
    *,
    realtime: RealtimeHub,
    tunnel: TunnelHubProtocol,
    crawler: TiktokCrawlerService,
    auto_prepare: Any,
) -> SaveProductMatchesResponse:
    """Atomically lock up to 5 Shopee products using the shared MAX_CONFIRMED_MATCHES advisory lock (TC-R2.9)."""
    unique_items: list[Any] = []
    seen_ext: set[str] = set()
    for it in body.items:
        ext = f"{it.shop_id.strip()}:{it.item_id.strip()}"
        if ext not in seen_ext:
            seen_ext.add(ext)
            unique_items.append(it)

    if len(unique_items) > MAX_CONFIRMED_MATCHES:
        async with with_tenant_tx(session, user.id):
            tp_chk = await find_tiktok_product(session, user.id, product_id)
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp_chk.id if tp_chk else None,
                    shopee_product_id=None,
                    action="SAVE_MATCHES_BLOCKED_MAX_5",
                    old_status=None,
                    new_status=None,
                    meta_json={"requested_count": len(unique_items), "max_matches": MAX_CONFIRMED_MATCHES},
                )
            )
            await session.flush()
        await session.commit()
        await log_activity(
            user.id,
            area="matching",
            level="WARNING",
            action_status="MATCH_BLOCKED",
            message=f"Bị chặn khóa {len(unique_items)} sản phẩm: tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee/SP TikTok.",
            response_code=409,
            realtime=realtime,
        )
        raise AppError(
            status_code=409,
            code=MATCH_LIMIT_ERROR_CODE,
            message=f"Mỗi sản phẩm TikTok chỉ được khóa tối đa {MAX_CONFIRMED_MATCHES} sản phẩm Shopee.",
            details={
                "max_matches": MAX_CONFIRMED_MATCHES,
                "requested_count": len(unique_items),
                "product_id": product_id,
            },
        )

    now = datetime.now(UTC)
    saved_matches: list[MatchedShopeeItem] = []

    async with with_tenant_tx(session, user.id):
        tp = await find_tiktok_product(session, user.id, product_id)
        if tp is None:
            raise AppError(status_code=404, code=ErrorCode.NOT_FOUND, message="Không tìm thấy sản phẩm TikTok.")

        # Shared advisory lock prevents concurrent confirm/bulk-confirm/save-matches from exceeding MAX_CONFIRMED_MATCHES
        await acquire_product_match_lock(session, user.id, [tp.id])

        if body.selected_image_index is not None:
            tp.selected_image_index = body.selected_image_index
        if body.crop_box is not None:
            tp.crop_box_json = body.crop_box.model_dump()
        tp.auto_match_status = "MATCHED" if unique_items else "PENDING"
        tp.updated_at = now

        keep_sp_ids: list[uuid.UUID] = []
        for it in unique_items:
            iid = it.item_id.strip()
            sid = it.shop_id.strip()
            ext = f"{sid}:{iid}"
            it_images = extract_shopee_images({"images": list(it.images)}, primary_url=it.image_url)
            base_sp_insert = pg_insert(ShopeeProduct).values(
                user_id=user.id,
                external_id=ext,
                item_id=iid,
                shop_id=sid,
                shop_name=it.shop_name,
                is_mall=it.is_mall,
                title=it.title,
                price_vnd=it.price_vnd,
                sold_count=it.sold_count,
                rating_star=Decimal(str(it.rating_star)),
                comm_rate=Decimal(str(it.comm_rate)),
                offer_link=it.offer_link or f"https://shopee.vn/product/{sid}/{iid}",
                image_url=it.image_url or (it_images[0] if it_images else ""),
                images_json=it_images[:MAX_SHOPEE_PRODUCT_IMAGES],
                updated_at=now,
            )
            sp_stmt = base_sp_insert.on_conflict_do_update(
                index_elements=["user_id", "external_id"],
                set_={
                    "title": it.title if it.title else ShopeeProduct.title,
                    "shop_name": it.shop_name if it.shop_name else ShopeeProduct.shop_name,
                    "is_mall": it.is_mall,
                    "price_vnd": it.price_vnd if it.price_vnd > 0 else ShopeeProduct.price_vnd,
                    "sold_count": it.sold_count if it.sold_count > 0 else ShopeeProduct.sold_count,
                    "rating_star": Decimal(str(it.rating_star)),
                    "comm_rate": Decimal(str(it.comm_rate)),
                    "offer_link": it.offer_link or f"https://shopee.vn/product/{sid}/{iid}",
                    "image_url": it.image_url if it.image_url else ShopeeProduct.image_url,
                    "images_json": case(
                        (
                            func.jsonb_array_length(ShopeeProduct.images_json)
                            > func.jsonb_array_length(base_sp_insert.excluded.images_json),
                            ShopeeProduct.images_json,
                        ),
                        else_=base_sp_insert.excluded.images_json,
                    ),
                    "updated_at": now,
                },
            ).returning(ShopeeProduct)
            sp = (await session.execute(sp_stmt)).scalar_one()
            keep_sp_ids.append(sp.id)

            pm = (
                await session.execute(
                    select(ProductMatch).where(
                        ProductMatch.user_id == user.id,
                        ProductMatch.tiktok_product_id == tp.id,
                        ProductMatch.shopee_product_id == sp.id,
                    )
                )
            ).scalar_one_or_none()
            if pm is None:
                pm = ProductMatch(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=sp.id,
                    confidence=Decimal(str(it.confidence)),
                    status="CONFIRMED",
                    source="manual",
                    image_index=tp.selected_image_index,
                    crop_box_json=tp.crop_box_json,
                )
                session.add(pm)
                await session.flush()
                old_st = None
            else:
                old_st = pm.status
                pm.status = "CONFIRMED"
                pm.confidence = Decimal(str(it.confidence))
                pm.updated_at = now
                await session.flush()

            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=sp.id,
                    action="SAVE_MATCH",
                    old_status=old_st,
                    new_status="CONFIRMED",
                    meta_json={"item_id": iid, "shop_id": sid},
                )
            )
            saved_matches.append(serialize_match(pm, sp))

        old_stmt = select(ProductMatch).where(
            ProductMatch.user_id == user.id,
            ProductMatch.tiktok_product_id == tp.id,
            ProductMatch.status == "CONFIRMED",
        )
        if keep_sp_ids:
            old_stmt = old_stmt.where(~ProductMatch.shopee_product_id.in_(keep_sp_ids))
        old_confirmed = (await session.execute(old_stmt)).scalars().all()
        for old_pm in old_confirmed:
            old_pm.status = "REVIEW"
            old_pm.updated_at = now
            session.add(
                MatchAudit(
                    user_id=user.id,
                    tiktok_product_id=tp.id,
                    shopee_product_id=old_pm.shopee_product_id,
                    action="UNCONFIRM_ON_SAVE",
                    old_status="CONFIRMED",
                    new_status="REVIEW",
                    meta_json={},
                )
            )
        await session.flush()
    await session.commit()

    await realtime.emit(
        user.id,
        "matching.updated",
        {"product_id": str(tp.product_id), "confirmed_count": len(saved_matches), "silent_tray": True},
    )
    await log_activity(
        user.id,
        area="matching",
        level="SUCCESS",
        action_status="MATCHED",
        message=f"Đã khóa {len(saved_matches)} sản phẩm Shopee cho sản phẩm TikTok #{tp.product_id}.",
        realtime=realtime,
    )
    if saved_matches:
        with contextlib.suppress(Exception):
            await auto_prepare.schedule_for_confirmed_products(
                user=user,
                tiktok_product_uuids=[tp.id],
                tunnel=tunnel,
                realtime=realtime,
                crawler=crawler,
            )
    return SaveProductMatchesResponse(
        product_id=str(tp.product_id),
        confirmed_count=len(saved_matches),
        matches=saved_matches,
    )
