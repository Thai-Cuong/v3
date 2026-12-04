"""Unit tests for Matching reject/restore status sync, multi-candidate row reject, and REJECTED filter (Gói 1.5)."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.security import create_access_token, hash_password
from app.models.auth import User
from app.models.matching import ProductMatch, ShopeeProduct
from app.models.tiktok import TiktokProduct

pytestmark = pytest.mark.asyncio


async def test_matching_reject_updates_product_status_supports_rejected_filter_and_restore(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    session = db_session
    user = User(
        email=f"match-rej-{uuid.uuid4().hex[:8]}@svs.local",
        password_hash=hash_password("MatchRej@2026!"),
        name="Matching Reject Tester",
        plan_code="free",
        email_verified=True,
    )
    session.add(user)
    await session.commit()

    # Seed: Product 1 has 12 REVIEW matches (>8 table slice cap) to verify full-row reject/restore.
    # Product 2 has 1 CONFIRMED + 1 REVIEW match to verify status precedence & CONFIRMED restore guard.
    async with with_tenant_tx(session, user.id):
        tp1 = TiktokProduct(
            user_id=user.id,
            product_id=f"1732{uuid.uuid4().int % 10**12:012d}",
            title="Áo Len Half Zip Test",
            anchor_keyword="ao len half zip",
            auto_match_status="REVIEW",
        )
        tp2 = TiktokProduct(
            user_id=user.id,
            product_id=f"1733{uuid.uuid4().int % 10**12:012d}",
            title="Áo Khoác Confirmed Test",
            anchor_keyword="ao khoac",
            auto_match_status="CONFIRMED",
        )
        session.add_all([tp1, tp2])
        await session.flush()

        for idx in range(12):
            sp = ShopeeProduct(
                user_id=user.id,
                external_id=f"sp_{idx}_{uuid.uuid4().hex[:8]}",
                item_id=str(40818481000 + idx),
                shop_id="123456789",
                shop_name="Zonef Official",
                title=f"Áo Len Half Zip Candidate {idx}",
                price_vnd=199000 + idx * 1000,
                comm_rate=Decimal("0.0800"),
            )
            session.add(sp)
            await session.flush()
            session.add(
                ProductMatch(
                    user_id=user.id,
                    tiktok_product_id=tp1.id,
                    shopee_product_id=sp.id,
                    confidence=Decimal(f"0.{95 - idx:02d}00"),
                    status="REVIEW",
                )
            )

        sp_conf = ShopeeProduct(
            user_id=user.id,
            external_id=f"sp_conf_{uuid.uuid4().hex[:8]}",
            item_id="50818481001",
            shop_id="123456789",
            shop_name="Zonef Official",
            title="Áo Khoác Confirmed Shopee",
            price_vnd=299000,
            comm_rate=Decimal("0.1000"),
        )
        sp_rev = ShopeeProduct(
            user_id=user.id,
            external_id=f"sp_rev_{uuid.uuid4().hex[:8]}",
            item_id="50818481002",
            shop_id="123456789",
            shop_name="Zonef Official",
            title="Áo Khoác Extra Review",
            price_vnd=289000,
            comm_rate=Decimal("0.0900"),
        )
        session.add_all([sp_conf, sp_rev])
        await session.flush()
        pm_conf = ProductMatch(
            user_id=user.id,
            tiktok_product_id=tp2.id,
            shopee_product_id=sp_conf.id,
            confidence=Decimal("0.9900"),
            status="CONFIRMED",
        )
        pm_rev = ProductMatch(
            user_id=user.id,
            tiktok_product_id=tp2.id,
            shopee_product_id=sp_rev.id,
            confidence=Decimal("0.8500"),
            status="REVIEW",
        )
        session.add_all([pm_conf, pm_rev])
        await session.flush()

        tp1_uuid = str(tp1.id)
        tp2_uuid = str(tp2.id)
        tp1_pid = str(tp1.product_id)
        tp2_pid = str(tp2.product_id)
        pm_conf_id = str(pm_conf.id)
        pm_rev_id = str(pm_rev.id)
    await session.commit()

    token = create_access_token(user_id=user.id, email=user.email)
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Reject entire row tp1 (all 12 REVIEW matches, even though table only caps at 8)
    rej_resp = await async_client.post(
        "/api/v3/matching/reject",
        headers=headers,
        json={"tiktok_product_id": tp1_uuid},
    )
    assert rej_resp.status_code == 200, rej_resp.text
    assert rej_resp.json()["updated"] == 12

    # 2. tp1 must NOT appear in REVIEW, MUST appear in REJECTED AND in default ALL view with rejected match IDs
    rev_after_rej = await async_client.get("/api/v3/matching/table?status=REVIEW", headers=headers)
    assert rev_after_rej.status_code == 200
    assert all(r["product_id"] != tp1_pid for r in rev_after_rej.json()["items"])

    rej_table = await async_client.get("/api/v3/matching/table?status=REJECTED", headers=headers)
    assert rej_table.status_code == 200
    rej_items = rej_table.json()["items"]
    assert len(rej_items) == 1
    assert rej_items[0]["product_id"] == tp1_pid
    assert rej_items[0]["auto_match_status"] == "REJECTED"
    assert len(rej_items[0]["matches"]) == 8
    assert all(m["status"] == "REJECTED" for m in rej_items[0]["matches"])

    all_table = await async_client.get("/api/v3/matching/table", headers=headers)
    assert all_table.status_code == 200
    tp1_in_all = next(r for r in all_table.json()["items"] if r["product_id"] == tp1_pid)
    assert tp1_in_all["auto_match_status"] == "REJECTED"
    assert len(tp1_in_all["matches"]) == 8
    assert tp1_in_all["matches"][0]["status"] == "REJECTED"

    # 3. Exact-branch guard: restore=True on a CONFIRMED match MUST NOT downgrade CONFIRMED -> REVIEW
    guard_resp = await async_client.post(
        "/api/v3/matching/reject",
        headers=headers,
        json={"match_ids": [pm_conf_id], "restore": True},
    )
    assert guard_resp.status_code == 200
    assert guard_resp.json()["updated"] == 0

    # 4. Precedence check: rejecting the extra REVIEW match on tp2 keeps tp2 auto_match_status == CONFIRMED
    rej_extra = await async_client.post(
        "/api/v3/matching/reject",
        headers=headers,
        json={"match_ids": [pm_rev_id]},
    )
    assert rej_extra.status_code == 200
    assert rej_extra.json()["updated"] == 1
    conf_table = await async_client.get("/api/v3/matching/table?status=CONFIRMED", headers=headers)
    tp2_row = next(r for r in conf_table.json()["items"] if r["product_id"] == tp2_pid)
    assert tp2_row["auto_match_status"] == "CONFIRMED"
    assert tp2_row["confirmed_count"] == 1

    # 5. Restore (Undo) tp1 via tiktok_product_id + restore=True -> all 12 back to REVIEW cleanly
    restore_resp = await async_client.post(
        "/api/v3/matching/reject",
        headers=headers,
        json={"tiktok_product_id": tp1_uuid, "restore": True},
    )
    assert restore_resp.status_code == 200, restore_resp.text
    assert restore_resp.json()["updated"] == 12

    rev_after_restore = await async_client.get("/api/v3/matching/table?status=REVIEW", headers=headers)
    assert rev_after_restore.status_code == 200
    restored_tp1 = next(r for r in rev_after_restore.json()["items"] if r["product_id"] == tp1_pid)
    assert restored_tp1["auto_match_status"] == "REVIEW"
    assert all(m["status"] == "REVIEW" for m in restored_tp1["matches"])

    # 6. Full-row reject parity on CONFIRMED row tp2 via tiktok_product_id
    rej_conf = await async_client.post(
        "/api/v3/matching/reject",
        headers=headers,
        json={"tiktok_product_id": tp2_uuid},
    )
    assert rej_conf.status_code == 200, rej_conf.text
    assert rej_conf.json()["updated"] == 1
    rej_conf_table = await async_client.get("/api/v3/matching/table?status=REJECTED", headers=headers)
    assert any(
        r["product_id"] == tp2_pid and r["auto_match_status"] == "REJECTED"
        for r in rej_conf_table.json()["items"]
    )
