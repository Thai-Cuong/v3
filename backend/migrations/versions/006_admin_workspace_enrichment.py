"""Enrich admin_get_customer_workspace JSONB with usage_today and full non-sensitive Shopee account details.

Revision ID: 006_admin_workspace_enrichment
Revises: 005_admin_separation_schema
Create Date: 2026-12-05 00:25:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "006_admin_workspace_enrichment"
down_revision: str | Sequence[str] | None = "005_admin_separation_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_get_customer_workspace(
            p_admin_id UUID,
            p_customer_id UUID,
            p_usage_date DATE DEFAULT CURRENT_DATE
        )
        RETURNS JSONB
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_user JSONB;
            v_usage JSONB;
            v_accounts JSONB;
            v_channels JSONB;
            v_devices JSONB;
            v_total_videos INT := 0;
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            SELECT jsonb_build_object(
                'id', u.id,
                'email', u.email,
                'name', u.name,
                'email_verified', u.email_verified,
                'plan_code', u.plan_code,
                'plan_display_name', pl.display_name,
                'plan_expires_at', u.plan_expires_at,
                'custom_limits_json', u.custom_limits_json,
                'is_suspended', u.is_suspended,
                'suspended_reason', u.suspended_reason,
                'created_at', u.created_at
            )
            INTO v_user
            FROM users u
            JOIN plans pl ON pl.code = u.plan_code
            WHERE u.id = p_customer_id;

            IF v_user IS NULL THEN
                RETURN NULL;
            END IF;

            SELECT jsonb_build_object(
                'usage_date', p_usage_date,
                'tiktok_requests_used', COALESCE(ud.tiktok_requests_used, 0),
                'shopee_requests_used', COALESCE(ud.shopee_requests_used, 0),
                'shopee_signs_used', COALESCE(ud.shopee_signs_used, 0),
                'publish_total_used', COALESCE(ud.publish_total_used, 0)
            )
            INTO v_usage
            FROM (SELECT 1) AS _one
            LEFT JOIN usage_daily ud
              ON ud.user_id = p_customer_id
             AND ud.usage_date = p_usage_date;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'id', sa.id,
                        'name', sa.name,
                        'username', COALESCE(sa.username, ''),
                        'nickname', COALESCE(sa.nickname, ''),
                        'avatar_url', COALESCE(sa.avatar_url, ''),
                        'spc_u', sa.spc_u,
                        'shop_id', COALESCE(sa.shop_id, ''),
                        'affiliate_id', COALESCE(sa.affiliate_id, ''),
                        'cookie_status', COALESCE(sa.cookie_status, 'UNKNOWN'),
                        'cookie_error', COALESCE(sa.cookie_error, ''),
                        'cookie_keys_json', COALESCE(sa.cookie_keys_json, '[]'::jsonb),
                        'has_spc_st', COALESCE(sa.has_spc_st, FALSE),
                        'egress_mode', COALESCE(sa.egress_mode, 'pc_tunnel'),
                        'proxy_meta_json', COALESCE(sa.proxy_meta_json, '{}'::jsonb),
                        'device_profile_name', COALESCE(sa.device_profile_name, ''),
                        'device_model', COALESCE(sa.device_model, ''),
                        'device_android_id', COALESCE(sa.device_android_id, ''),
                        'daily_quota', sa.daily_quota,
                        'perf_range', COALESCE(sa.perf_range, '30d'),
                        'no_cart_policy', COALESCE(sa.no_cart_policy, 'inherit'),
                        'enabled', COALESCE(sa.enabled, TRUE),
                        'notes', COALESCE(sa.notes, ''),
                        'published_today', COALESCE(uda.publish_count, 0),
                        'permissions_json', COALESCE(sa.permissions_json, '{}'::jsonb),
                        'finance_json', COALESCE(sa.finance_json, '{}'::jsonb),
                        'perf_30d_json', COALESCE(sa.perf_30d_json, '{}'::jsonb),
                        'notifications_json', COALESCE(sa.notifications_json, '[]'::jsonb),
                        'notifications_read_ids_json', COALESCE(sa.notifications_read_ids_json, '[]'::jsonb),
                        'last_checked_at', sa.last_checked_at,
                        'last_synced_at', sa.last_synced_at,
                        'created_at', sa.created_at,
                        'updated_at', sa.updated_at,
                        'recent_videos', COALESCE(rv.videos, '[]'::jsonb)
                    )
                    ORDER BY sa.created_at DESC
                ),
                '[]'::jsonb
            )
            INTO v_accounts
            FROM shopee_accounts sa
            LEFT JOIN usage_daily_accounts uda
              ON uda.user_id = sa.user_id
             AND uda.account_id = sa.id
             AND uda.usage_date = p_usage_date
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'post_id', sv.post_id,
                        'video_id', COALESCE(sv.video_id, ''),
                        'caption', COALESCE(sv.caption, ''),
                        'cover_url', COALESCE(sv.cover_url, ''),
                        'video_url', COALESCE(sv.video_url, ''),
                        'products_count', COALESCE(sv.products_count, 0),
                        'stats_json', COALESCE(sv.stats_json, '{}'::jsonb),
                        'posted_at', sv.posted_at
                    )
                    ORDER BY sv.posted_at DESC NULLS LAST, sv.synced_at DESC
                ) AS videos
                FROM (
                    SELECT *
                    FROM shopee_account_videos v
                    WHERE v.user_id = p_customer_id
                      AND v.account_id = sa.id
                    ORDER BY v.posted_at DESC NULLS LAST, v.synced_at DESC
                    LIMIT 50
                ) sv
            ) rv ON TRUE
            WHERE sa.user_id = p_customer_id
              AND sa.archived_at IS NULL;

            SELECT COUNT(*)::INT
            INTO v_total_videos
            FROM tiktok_videos tv
            WHERE tv.user_id = p_customer_id;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'id', tc.id,
                        'handle', tc.handle,
                        'display_name', COALESCE(NULLIF(tc.display_name, ''), tc.nickname, ''),
                        'follower_count', COALESCE(tc.follower_count, 0),
                        'video_count_saved', COALESCE(vc.saved_cnt, 0),
                        'downloaded_video_count', COALESCE(vc.dl_cnt, 0),
                        'mixed_video_count', COALESCE(vc.mix_cnt, 0),
                        'crawl_status', COALESCE(tc.crawl_status, 'IDLE'),
                        'crawl_error', COALESCE(tc.crawl_error, ''),
                        'last_crawled_at', tc.last_crawled_at
                    )
                    ORDER BY tc.created_at DESC
                ),
                '[]'::jsonb
            )
            INTO v_channels
            FROM tiktok_channels tc
            LEFT JOIN (
                SELECT
                    tv.channel_id,
                    COUNT(*)::INT AS saved_cnt,
                    COUNT(*) FILTER (WHERE tv.local_status IN ('DOWNLOADED', 'MIXED'))::INT AS dl_cnt,
                    COUNT(*) FILTER (WHERE tv.local_status = 'MIXED')::INT AS mix_cnt
                FROM tiktok_videos tv
                WHERE tv.user_id = p_customer_id
                  AND tv.channel_id IS NOT NULL
                GROUP BY tv.channel_id
            ) vc ON vc.channel_id = tc.id
            WHERE tc.user_id = p_customer_id
              AND tc.archived_at IS NULL;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'machine_id', dd.machine_id,
                        'hostname', COALESCE(dd.hostname, ''),
                        'os_label', COALESCE(dd.os_label, ''),
                        'app_version', COALESCE(dd.app_version, ''),
                        'is_online', dd.is_online,
                        'last_seen_at', dd.last_seen_at
                    )
                    ORDER BY dd.is_online DESC, dd.last_seen_at DESC NULLS LAST
                ),
                '[]'::jsonb
            )
            INTO v_devices
            FROM desktop_devices dd
            WHERE dd.user_id = p_customer_id;

            RETURN jsonb_build_object(
                'user', v_user,
                'usage_today', v_usage,
                'total_videos_count', v_total_videos,
                'shopee_accounts', v_accounts,
                'tiktok_channels', v_channels,
                'desktop_devices', v_devices
            );
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_get_customer_workspace(
            p_admin_id UUID,
            p_customer_id UUID,
            p_usage_date DATE DEFAULT CURRENT_DATE
        )
        RETURNS JSONB
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_user JSONB;
            v_accounts JSONB;
            v_channels JSONB;
            v_devices JSONB;
            v_total_videos INT := 0;
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            SELECT jsonb_build_object(
                'id', u.id,
                'email', u.email,
                'name', u.name,
                'email_verified', u.email_verified,
                'plan_code', u.plan_code,
                'plan_display_name', pl.display_name,
                'plan_expires_at', u.plan_expires_at,
                'custom_limits_json', u.custom_limits_json,
                'is_suspended', u.is_suspended,
                'suspended_reason', u.suspended_reason,
                'created_at', u.created_at
            )
            INTO v_user
            FROM users u
            JOIN plans pl ON pl.code = u.plan_code
            WHERE u.id = p_customer_id;

            IF v_user IS NULL THEN
                RETURN NULL;
            END IF;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'id', sa.id,
                        'name', sa.name,
                        'username', COALESCE(sa.username, ''),
                        'nickname', COALESCE(sa.nickname, ''),
                        'spc_u', sa.spc_u,
                        'shop_id', COALESCE(sa.shop_id, ''),
                        'affiliate_id', COALESCE(sa.affiliate_id, ''),
                        'cookie_status', COALESCE(sa.cookie_status, 'UNKNOWN'),
                        'egress_mode', COALESCE(sa.egress_mode, 'pc_tunnel'),
                        'device_model', COALESCE(sa.device_model, ''),
                        'daily_quota', sa.daily_quota,
                        'published_today', COALESCE(uda.publish_count, 0),
                        'permissions_json', COALESCE(sa.permissions_json, '{}'::jsonb),
                        'finance_json', COALESCE(sa.finance_json, '{}'::jsonb),
                        'perf_30d_json', COALESCE(sa.perf_30d_json, '{}'::jsonb),
                        'last_synced_at', sa.last_synced_at,
                        'recent_videos', COALESCE(rv.videos, '[]'::jsonb)
                    )
                    ORDER BY sa.created_at DESC
                ),
                '[]'::jsonb
            )
            INTO v_accounts
            FROM shopee_accounts sa
            LEFT JOIN usage_daily_accounts uda
              ON uda.user_id = sa.user_id
             AND uda.account_id = sa.id
             AND uda.usage_date = p_usage_date
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'post_id', sv.post_id,
                        'video_id', COALESCE(sv.video_id, ''),
                        'caption', COALESCE(sv.caption, ''),
                        'cover_url', COALESCE(sv.cover_url, ''),
                        'video_url', COALESCE(sv.video_url, ''),
                        'products_count', COALESCE(sv.products_count, 0),
                        'stats_json', COALESCE(sv.stats_json, '{}'::jsonb),
                        'posted_at', sv.posted_at
                    )
                    ORDER BY sv.posted_at DESC NULLS LAST, sv.synced_at DESC
                ) AS videos
                FROM (
                    SELECT *
                    FROM shopee_account_videos v
                    WHERE v.user_id = p_customer_id
                      AND v.account_id = sa.id
                    ORDER BY v.posted_at DESC NULLS LAST, v.synced_at DESC
                    LIMIT 20
                ) sv
            ) rv ON TRUE
            WHERE sa.user_id = p_customer_id
              AND sa.archived_at IS NULL;

            SELECT COUNT(*)::INT
            INTO v_total_videos
            FROM tiktok_videos tv
            WHERE tv.user_id = p_customer_id;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'id', tc.id,
                        'handle', tc.handle,
                        'display_name', COALESCE(NULLIF(tc.display_name, ''), tc.nickname, ''),
                        'follower_count', COALESCE(tc.follower_count, 0),
                        'video_count_saved', COALESCE(vc.saved_cnt, 0),
                        'downloaded_video_count', COALESCE(vc.dl_cnt, 0),
                        'mixed_video_count', COALESCE(vc.mix_cnt, 0),
                        'crawl_status', COALESCE(tc.crawl_status, 'IDLE'),
                        'crawl_error', COALESCE(tc.crawl_error, ''),
                        'last_crawled_at', tc.last_crawled_at
                    )
                    ORDER BY tc.created_at DESC
                ),
                '[]'::jsonb
            )
            INTO v_channels
            FROM tiktok_channels tc
            LEFT JOIN (
                SELECT
                    tv.channel_id,
                    COUNT(*)::INT AS saved_cnt,
                    COUNT(*) FILTER (WHERE tv.local_status IN ('DOWNLOADED', 'MIXED'))::INT AS dl_cnt,
                    COUNT(*) FILTER (WHERE tv.local_status = 'MIXED')::INT AS mix_cnt
                FROM tiktok_videos tv
                WHERE tv.user_id = p_customer_id
                  AND tv.channel_id IS NOT NULL
                GROUP BY tv.channel_id
            ) vc ON vc.channel_id = tc.id
            WHERE tc.user_id = p_customer_id
              AND tc.archived_at IS NULL;

            SELECT COALESCE(
                jsonb_agg(
                    jsonb_build_object(
                        'machine_id', dd.machine_id,
                        'hostname', COALESCE(dd.hostname, ''),
                        'os_label', COALESCE(dd.os_label, ''),
                        'app_version', COALESCE(dd.app_version, ''),
                        'is_online', dd.is_online,
                        'last_seen_at', dd.last_seen_at
                    )
                    ORDER BY dd.is_online DESC, dd.last_seen_at DESC NULLS LAST
                ),
                '[]'::jsonb
            )
            INTO v_devices
            FROM desktop_devices dd
            WHERE dd.user_id = p_customer_id;

            RETURN jsonb_build_object(
                'user', v_user,
                'total_videos_count', v_total_videos,
                'shopee_accounts', v_accounts,
                'tiktok_channels', v_channels,
                'desktop_devices', v_devices
            );
        END;
        $$;
        """
    )
