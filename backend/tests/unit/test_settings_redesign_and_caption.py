"""Unit tests for the Settings Redesign (27 settings / 5 tabs), Hardware Diagnostics, Retention=0 Cleanup, GMT+7 2d Analytics, and Empirical Caption Cleaner."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from httpx import AsyncClient

from app.main import app
from app.services.publishing.caption_builder import (
    MAX_SHOPEE_CAPTION_LENGTH,
    build_publish_caption,
    clean_product_title,
    clean_video_description,
)
from app.services.shopee.gateway_timeline import _range_timestamps_gmt7
from tests.conftest import UserFactory


def test_clean_product_title_empirical_noise_and_spec_whitelist() -> None:
    raw = "[ 𝐌𝐓𝐌 𝐒𝐓𝐎𝐑𝐄 ] Kem Chống Nắng Kiềm Dầu SPF50+ UV400 Freeship Xtra (Tặng kèm bông tẩy trang) Đủ size S-XL Mã SP092, sẵ...."
    cleaned = clean_product_title(raw, shop_name="MTM STORE")
    assert "MTM" not in cleaned
    assert "Freeship" not in cleaned
    assert "Tặng kèm" not in cleaned
    assert "SP092" not in cleaned
    assert "sẵ" not in cleaned
    assert "SPF50+" in cleaned
    assert "UV400" in cleaned
    assert "Kem Chống Nắng Kiềm Dầu" in cleaned

    # Preserve electronics/material specs while stripping warehouse SKU codes
    tech = clean_product_title("【Chính Hãng 100%】 Tai Nghe Bluetooth TWS ANC IP68 LED Pin 500mAh 5G Mã A204X Giá Sốc")
    assert "TWS" in tech
    assert "ANC" in tech
    assert "IP68" in tech
    assert "LED" in tech
    assert "500mAh" in tech
    assert "5G" in tech
    assert "A204X" not in tech
    assert "Chính Hãng" not in tech
    assert "Giá Sốc" not in tech


def test_clean_video_description_and_multi_product_a4_rule() -> None:
    desc = clean_video_description(
        "Set đồ đi biển siêu mát nhà @thanhdongian bấm vào giỏ vàng góc trái nha #thanhdongian #fyp #xuhuong",
        channel_handle="thanhdongian",
        channel_name="Thành Đơn Giản",
    )
    assert desc == "Set đồ đi biển siêu mát nhà"

    # Hashtag-only description cleans to empty so build_publish_caption falls back cleanly
    assert clean_video_description("#fyp #xuhuong #viral #thanhdongian", channel_handle="thanhdongian") == ""

    # Rule A4: >=2 confirmed Shopee products -> prioritize cleaned TikTok video description
    cap_multi = build_publish_caption(
        "{product_name} — xem ngay giỏ hàng góc trái {hashtags}",
        video_caption="Combo phối đồ đi học cực năng động #fyp #thanhdongian",
        products=[
            {"title": "[SALE] Áo sơ mi basic A102", "comm_rate": 8.0, "shop_name": "Shop A"},
            {"title": "[HOT] Chân váy xếp ly B205", "comm_rate": 16.5, "shop_name": "Shop B"},
        ],
        hashtags="#shopeevideo #review #sanphamhay",
        channel_handle="thanhdongian",
    )
    assert cap_multi.startswith("Combo phối đồ đi học cực năng động")
    assert len(cap_multi) <= MAX_SHOPEE_CAPTION_LENGTH

    # Rule A4 fallback: >=2 products + empty/hashtag-only video caption -> pick highest-commission cleaned Shopee product!
    cap_multi_fb = build_publish_caption(
        "{product_name} {hashtags}",
        video_caption="#fyp #xuhuong",
        products=[
            {"title": "[SALE] Áo sơ mi basic A102", "comm_rate": 8.0},
            {"title": "[CHÍNH HÃNG] Chân váy xếp ly cao cấp B205", "comm_rate": 18.0},
        ],
        hashtags="#shopeevideo #review",
    )
    assert "Chân váy xếp ly cao cấp" in cap_multi_fb
    assert "B205" not in cap_multi_fb
    assert len(cap_multi_fb) <= MAX_SHOPEE_CAPTION_LENGTH

    # Long hashtags must NEVER be cut mid-tag and must leave readable body space inside 150 chars
    cap_long_tags = build_publish_caption(
        "{product_name} — xem ngay giỏ hàng góc trái {hashtags}",
        product_title="Bộ 6 hộp bảo quản thực phẩm tủ lạnh nhựa PET trong suốt nắp khóa kín khí giữ tươi rau củ",
        hashtags="#shopeevideo #reviewchanthat #sanphamhaygiare #giadungthongminh #meovatnhabep #dealsocmoingay #xuhuongmuasam",
    )
    assert len(cap_long_tags) <= MAX_SHOPEE_CAPTION_LENGTH
    assert "Bộ 6 hộp bảo quản" in cap_long_tags
    for tok in cap_long_tags.split():
        if tok.startswith("#"):
            assert len(tok) > 5


def test_range_timestamps_gmt7_2d_and_yesterday() -> None:
    vn = timezone(timedelta(hours=7))
    # 2026-12-03 15:30:00 GMT+7
    fixed_now = int(datetime(2026, 12, 3, 15, 30, 0, tzinfo=vn).timestamp())

    s_2d, e_2d = _range_timestamps_gmt7("2d", now_ts=fixed_now)
    assert datetime.fromtimestamp(s_2d, tz=vn) == datetime(2026, 12, 1, 0, 0, 0, tzinfo=vn)
    assert e_2d == fixed_now

    s_y, e_y = _range_timestamps_gmt7("yesterday", now_ts=fixed_now)
    assert datetime.fromtimestamp(s_y, tz=vn) == datetime(2026, 12, 2, 0, 0, 0, tzinfo=vn)
    assert datetime.fromtimestamp(e_y, tz=vn) == datetime(2026, 12, 2, 23, 59, 59, tzinfo=vn)

    s_7d, _ = _range_timestamps_gmt7("7d", now_ts=fixed_now)
    assert datetime.fromtimestamp(s_7d, tz=vn) == datetime(2026, 11, 27, 0, 0, 0, tzinfo=vn)


async def test_diagnostics_hardware_profile_and_cleanup_retention_zero(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
) -> None:
    user, token, _ = await create_verified_user(email="hw_ret0@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}
    dispatched: list[tuple[str, dict[str, Any]]] = []

    class _FakeHub:
        def get_online_devices(self, user_id: str) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-hw-1", "hostname": "RTX-PC", "connected_at": "2026-12-03T00:00:00Z"}] if str(user_id) == str(user.id) else []

        async def dispatch(
            self,
            *,
            user_id: str,
            action: str,
            payload: dict[str, Any],
            target_machine_id: str | None = None,
            timeout_sec: float = 10.0,
        ) -> dict[str, Any]:
            _ = (user_id, target_machine_id, timeout_sec)
            dispatched.append((action, payload))
            if action == "disk_stats":
                return {"ok": True, "data": {"data_dir": "C:\\SVS", "ffmpeg_ok": True, "ffprobe_ok": True, "media_bytes": 100, "renders_bytes": 200, "total_bytes": 300, "orphan_parts_count": 2}}
            if action == "hardware_profile":
                return {
                    "ok": True,
                    "data": {
                        "os": "windows",
                        "arch": "amd64",
                        "cpu_model": "Intel Core i7-13700K",
                        "cpu_cores": 24,
                        "ram_gb": 32.0,
                        "gpu_name": "NVIDIA GeForce RTX 4070",
                        "gpu_vendor": "nvidia",
                        "gpus": ["NVIDIA GeForce RTX 4070"],
                        "ffmpeg_ok": True,
                        "available_encoders": ["h264_nvenc", "libx264"],
                        "recommended": {
                            "hw_accel": "nvenc",
                            "preset": "veryfast",
                            "threads": 4,
                            "mix_concurrency": 3,
                            "download_concurrency": 4,
                            "reason": "Phát hiện VGA NVIDIA RTX 4070.",
                        },
                    },
                }
            if action == "cleanup_storage":
                return {"ok": True, "data": {"parts_removed": 2, "renders_removed": 0, "freed_bytes": 512, "removed_asset_ids": []}}
            return {"ok": True, "data": {}}

    app.state.tunnel_hub = _FakeHub()
    try:
        # 1. Diagnostics returns detected hardware profile & recommendations, and ?refresh=true forwards refresh=True
        diag_res = await async_client.get("/api/v3/system/diagnostics", headers=headers)
        assert diag_res.status_code == 200, diag_res.text
        diag = diag_res.json()
        assert diag["hardware"]["gpu_name"] == "NVIDIA GeForce RTX 4070"
        assert diag["hardware"]["recommended"]["hw_accel"] == "nvenc"
        assert diag["hardware"]["recommended"]["mix_concurrency"] == 3
        hw_calls = [p for act, p in dispatched if act == "hardware_profile"]
        assert hw_calls[-1]["refresh"] is False

        diag_ref = await async_client.get("/api/v3/system/diagnostics?refresh=true", headers=headers)
        assert diag_ref.status_code == 200, diag_ref.text
        hw_calls = [p for act, p in dispatched if act == "hardware_profile"]
        assert hw_calls[-1]["refresh"] is True

        # 1b. Verify ffmpeg.preset schema has exact 4 choices (no "faster")
        schema_res = await async_client.get("/api/v3/settings/schema", headers=headers)
        assert schema_res.status_code == 200
        preset_item = next(i for i in schema_res.json()["items"] if i["key"] == "ffmpeg.preset")
        assert preset_item["options"] == ["superfast", "veryfast", "fast", "medium"]

        # 2. Save storage.retention_days = 0 and verify cleanup_storage passes retention_days=0 (NEVER coerced to 14!)
        save_res = await async_client.patch(
            "/api/v3/settings",
            headers=headers,
            json={"changes": {"storage.retention_days": 0}},
        )
        assert save_res.status_code == 200

        clean_res = await async_client.post("/api/v3/system/cleanup-storage", headers=headers)
        assert clean_res.status_code == 200
        assert clean_res.json()["retention_days"] == 0
        cleanup_calls = [p for act, p in dispatched if act == "cleanup_storage"]
        assert cleanup_calls[-1]["retention_days"] == 0

        # 3. Explicit query param retention_days=0 also honored verbatim
        clean_res2 = await async_client.post("/api/v3/system/cleanup-storage?retention_days=0", headers=headers)
        assert clean_res2.status_code == 200
        assert clean_res2.json()["retention_days"] == 0
    finally:
        app.state.tunnel_hub = None


async def test_ffmpeg_global_settings_always_override_hidden_preset_params(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    db_session: Any,
) -> None:
    from app.core.database import with_tenant_tx
    from app.models.studio import MediaAsset, MixPreset
    from app.models.tiktok import TiktokChannel, TiktokVideo
    from app.services.studio.presets import DEFAULT_ANDROID_CLEAN_PRESETS

    # Default presets must NOT carry hidden preset/fps/encoder overrides
    for spec in DEFAULT_ANDROID_CLEAN_PRESETS:
        p = spec["params"]
        assert "preset" not in p
        assert "fps" not in p
        assert "encoder" not in p

    user, token, _ = await create_verified_user(email="ffmpeg_override@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    # Save custom Tab 1 FFmpeg settings
    save = await async_client.patch(
        "/api/v3/settings",
        headers=headers,
        json={
            "changes": {
                "ffmpeg.hw_accel": "nvenc",
                "ffmpeg.preset": "superfast",
                "ffmpeg.threads": 4,
                "studio.timeline_fps": 60,
                "ffmpeg.crf": 20,
            }
        },
    )
    assert save.status_code == 200, save.text

    # Seed legacy MixPreset containing stale hidden preset/fps/crf/encoder + downloaded video
    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="mix_ov_ch")
        db_session.add(ch)
        await db_session.flush()
        asset = MediaAsset(
            user_id=user.id,
            asset_id="src_ov_001",
            device_machine_id="pc-ov-1",
            kind="SOURCE",
            byte_size=1024,
        )
        db_session.add(asset)
        vid = TiktokVideo(
            user_id=user.id,
            channel_id=ch.id,
            video_id="vid_ov_001",
            description="Test video",
            local_status="DOWNLOADED",
            asset_id="src_ov_001",
        )
        db_session.add(vid)
        preset = MixPreset(
            user_id=user.id,
            name="Legacy Preset",
            description="Contains stale hidden encoding fields",
            is_default=True,
            params_json={"android_clean": True, "preset": "medium", "fps": 25, "crf": 28, "encoder": "libx265", "speed": 1.03},
        )
        db_session.add(preset)
        await db_session.flush()
        preset_id = str(preset.id)
    await db_session.commit()

    mix_payloads: list[dict[str, Any]] = []

    class _FakeHub:
        def get_online_devices(self, user_id: str) -> list[dict[str, Any]]:
            return [{"machine_id": "pc-ov-1", "hostname": "PC", "connected_at": "2026-12-04T00:00:00Z"}] if str(user_id) == str(user.id) else []

        async def dispatch(self, *, user_id: str, action: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            _ = (user_id, kwargs)
            if action == "mix":
                mix_payloads.append(payload)
                return {
                    "ok": True,
                    "data": {
                        "asset_id": payload["dst_asset_id"],
                        "local_path": "C:\\SVS\\rnd.mp4",
                        "size_bytes": 2048,
                        "duration_ms": 10000,
                        "width": 1080,
                        "height": 1920,
                        "fps": 60,
                    },
                }
            return {"ok": True, "data": {}}

    app.state.tunnel_hub = _FakeHub()
    try:
        res = await async_client.post(
            "/api/v3/studio/mix/apply-bulk",
            headers=headers,
            json={"video_ids": ["vid_ov_001"], "preset_id": preset_id},
        )
        assert res.status_code == 200, res.text
        assert len(mix_payloads) == 1
        opts = mix_payloads[0]["options"]
        assert opts["encoder"] == "libx264"
        assert opts["hw_accel"] == "nvenc"
        assert opts["preset"] == "superfast"
        assert opts["threads"] == 4
        assert opts["fps"] == 60
        assert opts["crf"] == 20
        assert opts["speed"] == 1.03
    finally:
        app.state.tunnel_hub = None


async def test_auto_prepare_crawled_videos_no_cart_and_remembered_match(
    async_client: AsyncClient,
    create_verified_user: UserFactory,
    db_session: Any,
) -> None:
    from app.core.database import get_session_factory, with_tenant_tx
    from app.models.matching import ProductMatch, ShopeeProduct
    from app.models.tiktok import TiktokChannel, TiktokProduct, TiktokVideo, TiktokVideoProduct
    from app.services.studio.auto_prepare import AutoPrepareManager

    user, token, _ = await create_verified_user(email="auto_prep_crawl@test.local", plan_code="vip1")
    headers = {"Authorization": f"Bearer {token}"}

    async with with_tenant_tx(db_session, user.id):
        ch = TiktokChannel(user_id=user.id, handle="crawl_ap_ch")
        db_session.add(ch)
        await db_session.flush()
        tp_conf = TiktokProduct(user_id=user.id, product_id="tp_conf_1", title="Đã ghép")
        tp_pend = TiktokProduct(user_id=user.id, product_id="tp_pend_1", title="Chưa ghép")
        sp = ShopeeProduct(user_id=user.id, external_id="100:200", item_id="200", shop_id="100", title="Shopee SP")
        db_session.add_all([tp_conf, tp_pend, sp])
        await db_session.flush()
        db_session.add(
            ProductMatch(user_id=user.id, tiktok_product_id=tp_conf.id, shopee_product_id=sp.id, status="CONFIRMED")
        )
        v_nocart = TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="v_nocart", local_status="REMOTE")
        v_matched = TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="v_matched", local_status="REMOTE")
        v_unmatched = TiktokVideo(user_id=user.id, channel_id=ch.id, video_id="v_unmatched", local_status="REMOTE")
        db_session.add_all([v_nocart, v_matched, v_unmatched])
        await db_session.flush()
        db_session.add_all([
            TiktokVideoProduct(user_id=user.id, video_id="v_matched", product_id="tp_conf_1"),
            TiktokVideoProduct(user_id=user.id, video_id="v_unmatched", product_id="tp_pend_1"),
        ])
    await db_session.commit()

    class _SpyAutoPrepare(AutoPrepareManager):
        def __init__(self) -> None:
            super().__init__()
            self.enqueued: list[str] = []

        async def _enqueue_candidate_videos(self, *, candidate_videos: list[Any], **kwargs: Any) -> dict[str, Any]:
            _ = kwargs
            ids = [str(v.video_id) for v in candidate_videos]
            self.enqueued.extend(ids)
            return {"scheduled": len(ids), "video_ids": ids, "skipped_reason": ""}

    # Default settings: auto_prepare_on_match=True, auto_prepare_no_cart_videos=False -> ONLY v_matched!
    mgr1 = _SpyAutoPrepare()
    r1 = await mgr1.schedule_for_crawled_videos(
        user=user,
        video_ids=["v_nocart", "v_matched", "v_unmatched"],
        session_factory=get_session_factory(),
    )
    assert r1["video_ids"] == ["v_matched"]

    # Turn ON auto_prepare_no_cart_videos -> BOTH v_nocart AND v_matched are scheduled (never v_unmatched)!
    patch = await async_client.patch(
        "/api/v3/settings",
        headers=headers,
        json={"changes": {"pipeline.auto_prepare_no_cart_videos": True}},
    )
    assert patch.status_code == 200
    mgr2 = _SpyAutoPrepare()
    r2 = await mgr2.schedule_for_crawled_videos(
        user=user,
        video_ids=["v_nocart", "v_matched", "v_unmatched"],
        session_factory=get_session_factory(),
    )
    assert set(r2["video_ids"]) == {"v_nocart", "v_matched"}
