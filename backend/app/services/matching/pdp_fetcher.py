"""Shopee PDP image fetcher (0 Qiling, dynamic client-info) and Group 1 SIGNED_MOBILE commission refresher (AUD-010)."""

from __future__ import annotations

import re
import secrets
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlencode

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.core.errors import AppError
from app.models.auth import User
from app.models.matching import ShopeeProduct
from app.models.shopee import ShopeeAccount
from app.services.infra.egress_client import EgressInternalError
from app.services.matching.image_crop import (
    COMMISSION_BATCH_SIZE,
    PDP_AF_AC_CLI_ID,
    _account_request_context,
    _as_dict,
    _normalize_comm_rate,
    _normalize_price_vnd,
    _str_id,
    calc_pdp_if_none_match,
    extract_shopee_images,
)
from app.services.shopee.gateway_timeline import ShopeeGateway
from app.services.shopee.headers import DEFAULT_DEVICE_SDK, HeaderGroup

_FALLBACK_PDP_DEVICE_MODEL = "Pixel 7"


def build_pdp_client_info(account: ShopeeAccount | None) -> str:
    """Build dynamic `client-info` from account device identity (never hardcodes S22U device_id/model)."""
    dev_id = (account.device_android_id or "").strip() if account is not None else ""
    dev_model = (account.device_model or "").strip() if account is not None else ""
    if not dev_id:
        dev_id = secrets.token_hex(8)
    if not dev_model:
        dev_model = _FALLBACK_PDP_DEVICE_MODEL
    return f"device_id={dev_id};device_model={dev_model};os=0;os_version={DEFAULT_DEVICE_SDK};client_version=38527"


async def refresh_shopee_commissions(
    gateway: ShopeeGateway,
    session: AsyncSession,
    user: User,
    account: ShopeeAccount,
    pairs: list[tuple[str, str]],
    *,
    target_machine_id: str | None = None,
) -> list[dict[str, Any]]:
    """commission/01 (`POST /api/v1/affiliate/item/list`) — Group 1 SIGNED_MOBILE (AUD-010: attaches Qiling headers)."""
    if not pairs:
        return []
    cookie_str, proxy_url, egress_mode, dev = _account_request_context(account)
    uid_int = int(account.spc_u) if account.spc_u.isdigit() else 0
    updated_items: list[dict[str, Any]] = []

    for start in range(0, len(pairs), COMMISSION_BATCH_SIZE):
        chunk = pairs[start : start + COMMISSION_BATCH_SIZE]
        shop_item_ids: list[dict[str, Any]] = []
        for iid, sid in chunk:
            if iid.isdigit() and sid.isdigit():
                shop_item_ids.append(
                    {
                        "item_id": int(iid),
                        "shop_id": int(sid),
                        "campaign_token": "",
                        "free_sample_proof_status": 0,
                    }
                )
        if not shop_item_ids:
            continue

        resp = await gateway.request(
            session,
            user,
            method="POST",
            url="https://sv.shopee.vn/api/v1/affiliate/item/list",
            action="shopee.commission.item_list",
            cookie_str=cookie_str,
            egress_mode=egress_mode,
            proxy_url=proxy_url or None,
            account_id=account.id,
            device_profile_name=account.device_profile_name,
            device_info=dev,
            header_group=HeaderGroup.SIGNED_MOBILE,
            body_json={
                "uid": uid_int,
                "shop_item_ids": shop_item_ids,
                "need_item_info": True,
            },
            target_machine_id=target_machine_id,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {}
        raw_list = (
            payload.get("data", {}).get("items", [])
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
            else []
        )
        now = datetime.now(UTC)
        async with with_tenant_tx(session, user.id):
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                item_info = _as_dict(entry.get("item"))
                aff_info = _as_dict(entry.get("affiliate"))
                iid_str = _str_id(item_info.get("item_id"))
                sid_str = _str_id(item_info.get("shop_id"))
                if not iid_str or not sid_str:
                    continue
                ext_id = f"{sid_str}:{iid_str}"
                comm_val = _normalize_comm_rate(aff_info.get("comm_rate"))
                price_vnd = _normalize_price_vnd(item_info.get("price"))
                title = str(item_info.get("name") or "").strip()

                stmt = (
                    pg_insert(ShopeeProduct)
                    .values(
                        user_id=user.id,
                        external_id=ext_id,
                        item_id=iid_str,
                        shop_id=sid_str,
                        title=title,
                        price_vnd=price_vnd,
                        comm_rate=Decimal(str(comm_val)),
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=["user_id", "external_id"],
                        set_={
                            "comm_rate": Decimal(str(comm_val)),
                            "price_vnd": price_vnd if price_vnd > 0 else ShopeeProduct.price_vnd,
                            "title": title if title else ShopeeProduct.title,
                            "updated_at": now,
                        },
                    )
                )
                await session.execute(stmt)
                updated_items.append(
                    {
                        "item_id": iid_str,
                        "shop_id": sid_str,
                        "comm_rate": comm_val,
                        "price_vnd": price_vnd,
                        "title": title,
                    }
                )
        await session.commit()

    return updated_items


async def fetch_pdp_item_images(
    gateway: ShopeeGateway,
    user: User,
    account: ShopeeAccount | None,
    *,
    shop_id: str,
    item_id: str,
    target_machine_id: str | None = None,
) -> list[str]:
    """pdp_floating_window/01 (`GET mall.shopee.vn/api/v4/pdp/get`) with pure-Python `if-none-match-` (0 Qiling)."""
    shop_val: int | str = int(shop_id) if shop_id.isdigit() else shop_id
    item_val: int | str = int(item_id) if item_id.isdigit() else item_id
    params: dict[str, Any] = {
        "_pft": 536870911,
        "apm_fs": "true",
        "apm_p": "7",
        "apm_pid": "shopee/@shopee-rn/product-page/PRODUCT_PAGE",
        "apm_ts": int(time.time() * 1000),
        "incoming_pdp_page_scenario": 0,
        "incoming_pdp_page_source": 0,
        "item_id": item_val,
        "pdp_source": 0,
        "pdp_type": 0,
        "shop_id": shop_val,
        "tz_offset_in_minutes": 420,
    }
    qs = urlencode(params)
    url = f"https://mall.shopee.vn/api/v4/pdp/get?{qs}"
    if_none_match = calc_pdp_if_none_match(qs)

    raw_cookie = ""
    proxy_url = ""
    egress_mode: Literal["pc_tunnel", "proxy"] = "pc_tunnel"
    if account is not None:
        raw_cookie, proxy_url, egress_mode, _ = _account_request_context(account)

    cookie_parts = [p for p in (raw_cookie.strip(), "language=vi", "shopee_app_version=38527") if p]
    cookie_val = "; ".join(cookie_parts)
    m_csrf = re.search(r"csrftoken=([^;\s]+)", cookie_val)
    csrf_token = m_csrf.group(1) if m_csrf else ""

    headers: list[tuple[str, str]] = [
        ("Host", "mall.shopee.vn"),
        ("User-Agent", "okhttp/3.12.4 app_type=1 platform=native_android os_ver=34 appver=38527"),
        ("Content-Type", "application/json; charset=UTF-8"),
        ("X-API-SOURCE", "rn"),
        ("x-shopee-language", "vi"),
        ("x-sap-type", "Set-Cookie"),
        ("X-CSRFToken", csrf_token),
        ("client-info", build_pdp_client_info(account)),
        ("Client-Request-Id", f"{uuid.uuid4()}.10"),
        ("language", "vi"),
        ("x-shopee-client-timezone", "Asia/Ho_Chi_Minh"),
        ("if-none-match-", if_none_match),
        ("af-ac-cli-id", PDP_AF_AC_CLI_ID),
        ("Cookie", cookie_val),
    ]

    try:
        resp = await gateway._egress.request(
            user_id=user.id,
            egress_mode=egress_mode,
            method="GET",
            url=url,
            headers=headers,
            body_bytes=None,
            tls_profile="okhttp4_h1",
            proxy_url=proxy_url or None,
            target_machine_id=target_machine_id,
            follow_redirects=False,
            timeout_sec=15.0,
        )
    except EgressInternalError as exc:
        raise AppError(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
        ) from exc
    if resp.status_code != 200:
        return []
    try:
        payload = resp.json()
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    data_obj = _as_dict(payload.get("data"))
    item_obj = _as_dict(data_obj.get("item")) or _as_dict(payload.get("item"))
    return extract_shopee_images(item_obj)
