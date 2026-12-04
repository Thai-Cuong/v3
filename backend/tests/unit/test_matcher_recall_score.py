"""Unit tests for Shopee visual AI `search_info.recall_score_list[0].score` integration in MatcherEngine."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.matching.search_engine import MatcherEngine, extract_image_recall_score


def test_extract_image_recall_score_from_real_shopee_json_string() -> None:
    raw_item = {
        "item_basic": {"itemid": 41303059921, "shopid": 139301821},
        "search_info": json.dumps(
            {
                "request_id": "b11ba3af61c5853a5fa95c876df80a00",
                "item_cat_id": 100011,
                "best_match_key": "vn-11134207-7ras8-mav5ax3b7x7cf2",
                "recall_score_list": [
                    {"recall_level": 0, "score": 0.95770884},
                    {"recall_level": 3, "score": 0.77090156},
                ],
                "re_rank_score": 2,
                "item_similarity": 2,
            }
        ),
    }
    assert extract_image_recall_score(raw_item) == 0.9577


def test_extract_image_recall_score_prefers_recall_level_zero_and_handles_dict() -> None:
    raw_item = {
        "search_info": {
            "recall_score_list": [
                {"recall_level": 3, "score": 0.74},
                {"recall_level": 0, "score": 0.91234},
            ]
        }
    }
    assert extract_image_recall_score(raw_item) == 0.9123


def test_extract_image_recall_score_falls_back_to_first_positive_when_level_zero_missing_or_zero() -> None:
    raw_item = {
        "search_info": json.dumps(
            {
                "recall_score_list": [
                    {"recall_level": 0, "score": 0},
                    {"recall_level": 3, "score": 0.7643818},
                ]
            }
        )
    }
    assert extract_image_recall_score(raw_item) == 0.7644


@pytest.mark.parametrize(
    "raw_item",
    [
        None,
        {},
        {"search_info": ""},
        {"search_info": "{invalid-json"},
        {"search_info": "{}"},
        {"search_info": json.dumps({"recall_score_list": []})},
        {"search_info": json.dumps({"recall_score_list": [{"recall_level": 0, "score": 0}]})},
        {"search_info": json.dumps({"recall_score_list": [{"recall_level": 0, "score": float("nan")}]})},
    ],
)
def test_extract_image_recall_score_returns_none_when_absent_or_invalid(raw_item: Any) -> None:
    assert extract_image_recall_score(raw_item) is None


@pytest.mark.asyncio
async def test_search_by_image_uses_real_recall_score_with_rank_fallback() -> None:
    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeGateway:
        async def request(self, *args: Any, **kwargs: Any) -> _FakeResp:
            _ = (args, kwargs)
            return _FakeResp(
                {
                    "error": 0,
                    "data": {
                        "items": [
                            {
                                "item_basic": {
                                    "itemid": 41303059921,
                                    "shopid": 139301821,
                                    "name": "Quần Jeans Nam Trắng Ống Suông",
                                    "price": 70000000000,
                                    "historical_sold": 394,
                                    "item_rating": {"rating_star": 4.6},
                                    "images": ["vn-11134207-7ras8-mav5ax3b7x7cf2"],
                                },
                                "search_info": json.dumps(
                                    {"recall_score_list": [{"recall_level": 0, "score": 0.9481928}]}
                                ),
                            },
                            {
                                "item_basic": {
                                    "itemid": 17849171584,
                                    "shopid": 478675228,
                                    "name": "Quần Baggy Kaki Nam Nữ Ống Rộng",
                                    "price": 19000000000,
                                    "historical_sold": 24,
                                    "images": ["vn-11134207-kaki"],
                                },
                                "search_info": json.dumps(
                                    {"recall_score_list": [{"recall_level": 0, "score": 0.7215}]}
                                ),
                            },
                            {
                                "item_basic": {
                                    "itemid": 48209145696,
                                    "shopid": 59942362,
                                    "name": "Sản phẩm không có search_info (fallback)",
                                    "price": 45000000000,
                                    "historical_sold": 81,
                                    "images": ["vn-11134207-fallback"],
                                },
                            },
                        ]
                    },
                }
            )

    engine = MatcherEngine(gateway=_FakeGateway())  # type: ignore[arg-type]
    fake_user = SimpleNamespace(id=uuid.uuid4())
    fake_account = SimpleNamespace(
        id=uuid.uuid4(),
        cookie_whitelist_enc=None,
        cookie_raw_enc=None,
        proxy_url_enc=None,
        egress_mode="pc_tunnel",
        device_profile_name="pw_test_01",
        device_android_id="e02a5ecdb7e0bbb0",
        device_model="PGEM10",
    )

    cands = await engine.search_by_image(
        session=None,  # type: ignore[arg-type]
        user=fake_user,  # type: ignore[arg-type]
        account=fake_account,  # type: ignore[arg-type]
        image_md5="vn-11134114-test",
        bounding_box="93,341,121,343",
        limit=30,
    )

    assert len(cands) == 3
    assert cands[0].image_score == 0.9482
    assert cands[0].confidence == 0.9482
    assert cands[1].image_score == 0.7215
    assert cands[1].confidence == 0.7215
    # idx=2 has no search_info -> preserves rank fallback `max(0.45, 0.96 - 2 * 0.03) = 0.9`
    assert cands[2].image_score == 0.9
    assert cands[2].confidence == 0.9
