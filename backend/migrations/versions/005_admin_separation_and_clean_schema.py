"""Separate Admin Portal schema, harden SQL SECURITY DEFINER functions, and clean schema.

Revision ID: 005_admin_separation_schema
Revises: 004_drop_account_group_name
Create Date: 2026-12-04 17:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "005_admin_separation_schema"
down_revision: str | Sequence[str] | None = "004_drop_account_group_name"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # =========================================================================
    # 1. CREATE 3 NEW GLOBAL ADMIN TABLES (NO RLS)
    # =========================================================================
    op.execute(
        """
        CREATE TABLE admin_users (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            full_name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'operator' CHECK (role IN ('super_admin', 'operator')),
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            totp_secret_enc BYTEA NULL,
            failed_login_count INT NOT NULL DEFAULT 0,
            locked_until TIMESTAMPTZ NULL,
            last_login_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE admin_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            admin_id UUID NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
            refresh_token_hash TEXT NOT NULL UNIQUE,
            user_agent TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            expires_at TIMESTAMPTZ NOT NULL,
            rotated_at TIMESTAMPTZ NULL,
            revoked_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS ix_admin_sessions_admin_id
            ON admin_sessions (admin_id);

        CREATE TABLE admin_audit_logs (
            id BIGSERIAL PRIMARY KEY,
            admin_id UUID NULL REFERENCES admin_users(id) ON DELETE SET NULL,
            action TEXT NOT NULL,
            target_type TEXT NOT NULL CHECK (target_type IN ('user', 'plan', 'shopee_uid', 'admin', 'system')),
            target_id TEXT NOT NULL DEFAULT '',
            before_json JSONB NULL,
            after_json JSONB NULL,
            reason TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS ix_admin_audit_logs_created_at
            ON admin_audit_logs (created_at DESC);
        CREATE INDEX IF NOT EXISTS ix_admin_audit_logs_target
            ON admin_audit_logs (target_type, target_id);
        """
    )

    # =========================================================================
    # 2. ADDITIVE & NON-DESTRUCTIVE UPGRADES TO EXISTING TABLES
    # =========================================================================
    op.execute(
        """
        ALTER TABLE plans
            ADD COLUMN IF NOT EXISTS duration_days INT NULL,
            ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

        UPDATE plans
        SET duration_days = CASE
                WHEN (extra_limits_json->>'duration_days') ~ '^[0-9]+$'
                     AND (extra_limits_json->>'duration_days')::INT > 0
                    THEN (extra_limits_json->>'duration_days')::INT
                ELSE NULL
            END,
            extra_limits_json = COALESCE(extra_limits_json, '{}'::jsonb) - 'duration_days';

        ALTER TABLE plans
            RENAME COLUMN extra_limits_json TO fair_use_json;

        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS suspended_reason TEXT NOT NULL DEFAULT '';

        ALTER TABLE mix_presets
            ADD CONSTRAINT uq_mix_presets_user_id UNIQUE (user_id, id);

        ALTER TABLE publish_campaigns
            ADD COLUMN IF NOT EXISTS last_scheduled_date DATE NULL;

        ALTER TABLE publish_jobs
            ADD COLUMN IF NOT EXISTS target_machine_id TEXT NULL,
            ADD COLUMN IF NOT EXISTS preset_id UUID NULL;

        ALTER TABLE publish_jobs
            ADD CONSTRAINT fk_publish_jobs_preset
            FOREIGN KEY (user_id, preset_id)
            REFERENCES mix_presets (user_id, id)
            ON DELETE SET NULL (preset_id);

        CREATE INDEX IF NOT EXISTS ix_tiktok_videos_user_mix_status
            ON tiktok_videos (user_id, mix_status);
        """
    )

    # =========================================================================
    # 3. DROP CHANGED / LEGACY SECURITY DEFINER SIGNATURES & CREATE ALL 17
    # =========================================================================
    op.execute(
        """
        DROP FUNCTION IF EXISTS get_runnable_publish_jobs(INT);
        DROP FUNCTION IF EXISTS recover_stale_running_publish_jobs(INT);
        DROP FUNCTION IF EXISTS recover_stale_background_jobs(INT);
        DROP FUNCTION IF EXISTS admin_list_users_overview(UUID, DATE, TEXT, INT, INT);
        DROP FUNCTION IF EXISTS admin_get_usage_summary(UUID, DATE, DATE, UUID);
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN, BOOLEAN);
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN);
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN);
        """
    )

    # Core #3: get_runnable_publish_jobs (adds attempt_count to RETURNS TABLE)
    op.execute(
        """
        CREATE FUNCTION get_runnable_publish_jobs(p_limit INT DEFAULT 10)
        RETURNS TABLE(id UUID, user_id UUID, attempt_count INT)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            RETURN QUERY
            WITH per_account AS (
                SELECT DISTINCT ON (p.user_id, p.account_id)
                    p.id,
                    COALESCE(p.scheduled_at, p.created_at) AS due_at
                FROM publish_jobs p
                JOIN users u
                  ON u.id = p.user_id
                 AND u.is_suspended = FALSE
                JOIN shopee_accounts a
                  ON a.id = p.account_id
                 AND a.archived_at IS NULL
                 AND a.enabled = TRUE
                WHERE (
                    (p.status = 'SCHEDULED' AND (p.scheduled_at IS NULL OR p.scheduled_at <= NOW()))
                    OR (
                        p.status = 'READY'
                        AND (p.lease_expires_at IS NULL OR p.lease_expires_at <= NOW())
                    )
                    OR (
                        p.status = 'RETRY_WAIT'
                        AND p.checkpoint = 'CLAIMED'
                        AND p.attempt_count < 3
                        AND (p.next_retry_at IS NULL OR p.next_retry_at <= NOW())
                    )
                )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM publish_jobs r
                      WHERE r.user_id = p.user_id
                        AND r.account_id = p.account_id
                        AND (
                            r.status = 'RUNNING'
                            OR (
                                r.status = 'READY'
                                AND r.lease_expires_at IS NOT NULL
                                AND r.lease_expires_at > NOW()
                            )
                        )
                  )
                ORDER BY p.user_id, p.account_id, COALESCE(p.scheduled_at, p.created_at) ASC, p.created_at ASC, p.id ASC
            ),
            eligible AS (
                SELECT p.id
                FROM publish_jobs p
                JOIN per_account pa ON pa.id = p.id
                WHERE (
                    (p.status = 'SCHEDULED' AND (p.scheduled_at IS NULL OR p.scheduled_at <= NOW()))
                    OR (
                        p.status = 'READY'
                        AND (p.lease_expires_at IS NULL OR p.lease_expires_at <= NOW())
                    )
                    OR (
                        p.status = 'RETRY_WAIT'
                        AND p.checkpoint = 'CLAIMED'
                        AND p.attempt_count < 3
                        AND (p.next_retry_at IS NULL OR p.next_retry_at <= NOW())
                    )
                )
                ORDER BY pa.due_at ASC, p.created_at ASC, p.id ASC
                LIMIT GREATEST(COALESCE(p_limit, 10), 1)
                FOR UPDATE OF p SKIP LOCKED
            )
            UPDATE publish_jobs pj
            SET status = 'READY',
                lease_expires_at = NOW() + INTERVAL '120 seconds',
                updated_at = NOW()
            FROM eligible e
            WHERE pj.id = e.id
            RETURNING pj.id, pj.user_id, pj.attempt_count;
        END;
        $$;
        """
    )

    # Core #4: recover_stale_running_publish_jobs
    op.execute(
        """
        CREATE FUNCTION recover_stale_running_publish_jobs(p_stale_minutes INT DEFAULT 15)
        RETURNS INT
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_retry_count INT := 0;
            v_unknown_count INT := 0;
            v_failed_count INT := 0;
            v_cutoff TIMESTAMPTZ := NOW() - make_interval(mins => GREATEST(COALESCE(p_stale_minutes, 15), 1));
        BEGIN
            UPDATE publish_jobs
            SET status = 'RETRY_WAIT',
                next_retry_at = NOW() + INTERVAL '1 minute',
                lease_token = NULL,
                lease_expires_at = NULL,
                updated_at = NOW()
            WHERE status = 'RUNNING'
              AND (
                  (lease_expires_at IS NOT NULL AND lease_expires_at < NOW())
                  OR (lease_expires_at IS NULL AND updated_at < v_cutoff)
              )
              AND checkpoint = 'CLAIMED'
              AND attempt_count < 3;
            GET DIAGNOSTICS v_retry_count = ROW_COUNT;

            UPDATE publish_jobs
            SET status = 'FAILED',
                lease_token = NULL,
                lease_expires_at = NULL,
                error_code = COALESCE(NULLIF(error_code, ''), 'MAX_RETRIES_EXCEEDED'),
                error_message = COALESCE(NULLIF(error_message, ''), 'Lease expired after maximum retry attempts'),
                updated_at = NOW()
            WHERE status = 'RUNNING'
              AND (
                  (lease_expires_at IS NOT NULL AND lease_expires_at < NOW())
                  OR (lease_expires_at IS NULL AND updated_at < v_cutoff)
              )
              AND checkpoint = 'CLAIMED'
              AND attempt_count >= 3;
            GET DIAGNOSTICS v_failed_count = ROW_COUNT;

            UPDATE publish_jobs
            SET status = 'OUTCOME_UNKNOWN',
                lease_token = NULL,
                lease_expires_at = NULL,
                error_code = COALESCE(NULLIF(error_code, ''), 'LEASE_EXPIRED_AFTER_SIDE_EFFECT'),
                error_message = COALESCE(NULLIF(error_message, ''), 'Worker lease expired after external side effect; manual outcome review required'),
                updated_at = NOW()
            WHERE status = 'RUNNING'
              AND (
                  (lease_expires_at IS NOT NULL AND lease_expires_at < NOW())
                  OR (lease_expires_at IS NULL AND updated_at < v_cutoff)
              )
              AND checkpoint <> 'CLAIMED';
            GET DIAGNOSTICS v_unknown_count = ROW_COUNT;

            RETURN v_retry_count + v_failed_count + v_unknown_count;
        END;
        $$;
        """
    )

    # Core #5: recover_stale_background_jobs (now also recovers download_jobs > stale_minutes)
    op.execute(
        """
        CREATE FUNCTION recover_stale_background_jobs(p_stale_minutes INT DEFAULT 30)
        RETURNS TABLE(render_recovered INT, preparing_mix_recovered INT, download_recovered INT)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_render INT := 0;
            v_mix INT := 0;
            v_download INT := 0;
            v_cutoff TIMESTAMPTZ := NOW() - make_interval(mins => GREATEST(COALESCE(p_stale_minutes, 30), 1));
        BEGIN
            WITH failed_renders AS (
                UPDATE render_jobs
                SET status = 'FAILED',
                    error = COALESCE(NULLIF(error, ''), 'RENDER_INTERRUPTED'),
                    updated_at = NOW()
                WHERE status IN ('QUEUED', 'RUNNING')
                  AND updated_at < v_cutoff
                RETURNING user_id, video_id
            ),
            sync_videos AS (
                UPDATE tiktok_videos tv
                SET mix_status = 'FAILED',
                    updated_at = NOW()
                FROM failed_renders fr
                WHERE tv.user_id = fr.user_id
                  AND tv.video_id = fr.video_id
            )
            SELECT COUNT(*)::INT INTO v_render FROM failed_renders;

            UPDATE publish_jobs
            SET status = 'FAILED',
                error_code = 'PREPARE_INTERRUPTED',
                error_message = COALESCE(NULLIF(error_message, ''), 'Preparing mix interrupted by worker restart'),
                updated_at = NOW()
            WHERE status = 'PREPARING_MIX'
              AND updated_at < v_cutoff;
            GET DIAGNOSTICS v_mix = ROW_COUNT;

            UPDATE download_jobs
            SET status = 'FAILED',
                error = COALESCE(NULLIF(error, ''), 'DOWNLOAD_TIMEOUT'),
                updated_at = NOW()
            WHERE status IN ('QUEUED', 'DOWNLOADING')
              AND updated_at < v_cutoff;
            GET DIAGNOSTICS v_download = ROW_COUNT;

            RETURN QUERY SELECT v_render, v_mix, v_download;
        END;
        $$;
        """
    )

    # Core #6: cleanup_expired_records (adds admin_sessions & email_outbox > 90d)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION cleanup_expired_records()
        RETURNS JSONB
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_sessions INT := 0;
            v_admin_sessions INT := 0;
            v_tokens INT := 0;
            v_outbox INT := 0;
            v_events INT := 0;
            v_ledger INT := 0;
        BEGIN
            DELETE FROM user_sessions
            WHERE expires_at < NOW() - INTERVAL '1 day'
               OR (revoked_at IS NOT NULL AND revoked_at < NOW() - INTERVAL '7 days');
            GET DIAGNOSTICS v_sessions = ROW_COUNT;

            DELETE FROM admin_sessions
            WHERE expires_at < NOW() - INTERVAL '1 day'
               OR (revoked_at IS NOT NULL AND revoked_at < NOW() - INTERVAL '7 days');
            GET DIAGNOSTICS v_admin_sessions = ROW_COUNT;

            DELETE FROM email_tokens
            WHERE expires_at < NOW() - INTERVAL '1 day';
            GET DIAGNOSTICS v_tokens = ROW_COUNT;

            DELETE FROM email_outbox
            WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_outbox = ROW_COUNT;

            DELETE FROM activity_events
            WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_events = ROW_COUNT;

            DELETE FROM api_usage_ledger
            WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_ledger = ROW_COUNT;

            RETURN jsonb_build_object(
                'user_sessions', v_sessions,
                'admin_sessions', v_admin_sessions,
                'email_tokens', v_tokens,
                'email_outbox', v_outbox,
                'activity_events', v_events,
                'api_usage_ledger', v_ledger
            );
        END;
        $$;
        """
    )

    # Core #8 (NEW): get_due_publish_campaigns
    op.execute(
        """
        CREATE FUNCTION get_due_publish_campaigns(p_target_date DATE)
        RETURNS TABLE(user_id UUID, campaign_id UUID)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT c.user_id, c.id AS campaign_id
            FROM publish_campaigns c
            JOIN users u
              ON u.id = c.user_id
             AND u.is_suspended = FALSE
             AND (u.plan_expires_at IS NULL OR u.plan_expires_at > NOW())
            JOIN shopee_accounts a
              ON a.id = c.account_id
             AND a.user_id = c.user_id
             AND a.archived_at IS NULL
             AND a.enabled = TRUE
            WHERE c.enabled = TRUE
              AND (c.last_scheduled_date IS NULL OR c.last_scheduled_date < p_target_date)
            ORDER BY c.created_at ASC;
        $$;
        """
    )

    # Core #9 (NEW): get_users_for_disk_gc
    op.execute(
        """
        CREATE FUNCTION get_users_for_disk_gc()
        RETURNS TABLE(user_id UUID, retention_days INT, protected_asset_ids TEXT[])
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            WITH active_users AS (
                SELECT DISTINCT d.user_id
                FROM desktop_devices d
                JOIN users u ON u.id = d.user_id AND u.is_suspended = FALSE
            ),
            ret_settings AS (
                SELECT
                    us.user_id,
                    CASE
                        WHEN jsonb_typeof(us.value_json) = 'number'
                            THEN GREATEST(LEAST((us.value_json#>>'{}')::NUMERIC::INT, 365), 0)
                        ELSE 14
                    END AS retention_days
                FROM user_settings us
                WHERE us.key = 'storage.retention_days'
            ),
            protected AS (
                SELECT uid, asset_id
                FROM (
                    SELECT pj.user_id AS uid, pj.local_asset_id AS asset_id
                    FROM publish_jobs pj
                    WHERE pj.status NOT IN ('PUBLISHED', 'DRYRUN_OK', 'FAILED', 'CANCELLED')
                      AND pj.local_asset_id <> ''
                    UNION
                    SELECT pj.user_id AS uid, tv.asset_id AS asset_id
                    FROM publish_jobs pj
                    JOIN tiktok_videos tv
                      ON tv.user_id = pj.user_id
                     AND tv.video_id = pj.tiktok_video_id
                    WHERE pj.status NOT IN ('PUBLISHED', 'DRYRUN_OK', 'FAILED', 'CANCELLED')
                      AND tv.asset_id <> ''
                    UNION
                    SELECT pj.user_id AS uid, tv.latest_render_asset_id AS asset_id
                    FROM publish_jobs pj
                    JOIN tiktok_videos tv
                      ON tv.user_id = pj.user_id
                     AND tv.video_id = pj.tiktok_video_id
                    WHERE pj.status NOT IN ('PUBLISHED', 'DRYRUN_OK', 'FAILED', 'CANCELLED')
                      AND tv.latest_render_asset_id <> ''
                    UNION
                    SELECT rj.user_id AS uid, rj.output_asset_id AS asset_id
                    FROM render_jobs rj
                    WHERE rj.status IN ('QUEUED', 'RUNNING')
                      AND rj.output_asset_id <> ''
                    UNION
                    SELECT dj.user_id AS uid, dj.asset_id AS asset_id
                    FROM download_jobs dj
                    WHERE dj.status IN ('QUEUED', 'DOWNLOADING')
                      AND dj.asset_id <> ''
                ) s
                WHERE asset_id IS NOT NULL AND asset_id <> ''
            )
            SELECT
                au.user_id,
                COALESCE(rs.retention_days, 14)::INT AS retention_days,
                COALESCE(ARRAY_AGG(DISTINCT pr.asset_id) FILTER (WHERE pr.asset_id IS NOT NULL), ARRAY[]::TEXT[]) AS protected_asset_ids
            FROM active_users au
            LEFT JOIN ret_settings rs ON rs.user_id = au.user_id
            LEFT JOIN protected pr ON pr.uid = au.user_id
            GROUP BY au.user_id, rs.retention_days;
        $$;
        """
    )

    # Admin #10: admin_list_users_overview (drops role, adds suspended_reason)
    op.execute(
        """
        CREATE FUNCTION admin_list_users_overview(
            p_admin_id UUID,
            p_usage_date DATE,
            p_search TEXT DEFAULT '',
            p_limit INT DEFAULT 50,
            p_offset INT DEFAULT 0
        )
        RETURNS TABLE(
            id UUID,
            email TEXT,
            name TEXT,
            email_verified BOOLEAN,
            plan_code TEXT,
            plan_display_name TEXT,
            plan_expires_at TIMESTAMPTZ,
            is_suspended BOOLEAN,
            suspended_reason TEXT,
            created_at TIMESTAMPTZ,
            shopee_accounts_count BIGINT,
            tiktok_requests_used INT,
            shopee_requests_used INT,
            shopee_signs_used INT,
            publish_total_used INT,
            daily_api_units_limit INT,
            total_count BIGINT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_search TEXT := COALESCE(trim(p_search), '');
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            RETURN QUERY
            WITH filtered AS (
                SELECT u.id
                FROM users u
                WHERE v_search = ''
                   OR u.email ILIKE '%' || v_search || '%'
                   OR u.name ILIKE '%' || v_search || '%'
            ),
            counted AS (
                SELECT COUNT(*)::BIGINT AS cnt FROM filtered
            )
            SELECT
                u.id,
                u.email,
                u.name,
                u.email_verified,
                u.plan_code,
                pl.display_name AS plan_display_name,
                u.plan_expires_at,
                u.is_suspended,
                u.suspended_reason,
                u.created_at,
                COALESCE(acc.cnt, 0)::BIGINT AS shopee_accounts_count,
                COALESCE(ud.tiktok_requests_used, 0)::INT AS tiktok_requests_used,
                COALESCE(ud.shopee_requests_used, 0)::INT AS shopee_requests_used,
                COALESCE(ud.shopee_signs_used, 0)::INT AS shopee_signs_used,
                COALESCE(ud.publish_total_used, 0)::INT AS publish_total_used,
                pl.daily_api_units_limit::INT AS daily_api_units_limit,
                c.cnt AS total_count
            FROM filtered f
            JOIN users u ON u.id = f.id
            JOIN plans pl ON pl.code = u.plan_code
            CROSS JOIN counted c
            LEFT JOIN (
                SELECT sa.user_id, COUNT(*)::BIGINT AS cnt
                FROM shopee_accounts sa
                WHERE sa.archived_at IS NULL
                GROUP BY sa.user_id
            ) acc ON acc.user_id = u.id
            LEFT JOIN usage_daily ud
              ON ud.user_id = u.id
             AND ud.usage_date = p_usage_date
            ORDER BY u.created_at DESC
            LIMIT GREATEST(LEAST(COALESCE(p_limit, 50), 200), 1)
            OFFSET GREATEST(COALESCE(p_offset, 0), 0);
        END;
        $$;
        """
    )

    # Admin #11 (NEW): admin_get_customer_workspace (zero with_tenant_tx!)
    op.execute(
        """
        CREATE FUNCTION admin_get_customer_workspace(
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

    # Admin #12 (NEW): admin_list_global_shopee_accounts (SQL pagination & filter)
    op.execute(
        """
        CREATE FUNCTION admin_list_global_shopee_accounts(
            p_admin_id UUID,
            p_search TEXT DEFAULT '',
            p_status TEXT DEFAULT '',
            p_limit INT DEFAULT 50,
            p_offset INT DEFAULT 0
        )
        RETURNS TABLE(
            id UUID,
            owner_user_id UUID,
            owner_email TEXT,
            owner_name TEXT,
            owner_plan_code TEXT,
            name TEXT,
            username TEXT,
            nickname TEXT,
            spc_u TEXT,
            shop_id TEXT,
            affiliate_id TEXT,
            cookie_status TEXT,
            egress_mode TEXT,
            device_model TEXT,
            permissions_json JSONB,
            perf_30d_json JSONB,
            last_synced_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ,
            total_count BIGINT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_search TEXT := COALESCE(trim(p_search), '');
            v_status TEXT := UPPER(COALESCE(trim(p_status), ''));
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            RETURN QUERY
            WITH filtered AS (
                SELECT sa.id
                FROM shopee_accounts sa
                JOIN users u ON u.id = sa.user_id
                WHERE sa.archived_at IS NULL
                  AND (v_status = '' OR UPPER(COALESCE(sa.cookie_status, '')) = v_status)
                  AND (
                      v_search = ''
                      OR u.email ILIKE '%' || v_search || '%'
                      OR u.name ILIKE '%' || v_search || '%'
                      OR sa.name ILIKE '%' || v_search || '%'
                      OR sa.username ILIKE '%' || v_search || '%'
                      OR sa.nickname ILIKE '%' || v_search || '%'
                      OR sa.spc_u ILIKE '%' || v_search || '%'
                      OR sa.shop_id ILIKE '%' || v_search || '%'
                      OR sa.affiliate_id ILIKE '%' || v_search || '%'
                  )
            ),
            counted AS (
                SELECT COUNT(*)::BIGINT AS cnt FROM filtered
            )
            SELECT
                sa.id,
                sa.user_id AS owner_user_id,
                u.email AS owner_email,
                u.name AS owner_name,
                u.plan_code AS owner_plan_code,
                sa.name,
                COALESCE(sa.username, '') AS username,
                COALESCE(sa.nickname, '') AS nickname,
                sa.spc_u,
                COALESCE(sa.shop_id, '') AS shop_id,
                COALESCE(sa.affiliate_id, '') AS affiliate_id,
                COALESCE(sa.cookie_status, 'UNKNOWN') AS cookie_status,
                COALESCE(sa.egress_mode, 'pc_tunnel') AS egress_mode,
                COALESCE(sa.device_model, '') AS device_model,
                COALESCE(sa.permissions_json, '{}'::jsonb) AS permissions_json,
                COALESCE(sa.perf_30d_json, '{}'::jsonb) AS perf_30d_json,
                sa.last_synced_at,
                sa.updated_at,
                c.cnt AS total_count
            FROM filtered f
            JOIN shopee_accounts sa ON sa.id = f.id
            JOIN users u ON u.id = sa.user_id
            CROSS JOIN counted c
            ORDER BY sa.updated_at DESC
            LIMIT GREATEST(LEAST(COALESCE(p_limit, 50), 200), 1)
            OFFSET GREATEST(COALESCE(p_offset, 0), 0);
        END;
        $$;
        """
    )

    # Admin #13: admin_get_usage_summary
    op.execute(
        """
        CREATE FUNCTION admin_get_usage_summary(
            p_admin_id UUID,
            p_date_from DATE,
            p_date_to DATE,
            p_target_user_id UUID DEFAULT NULL
        )
        RETURNS TABLE(
            usage_date DATE,
            user_id UUID,
            email TEXT,
            plan_code TEXT,
            tiktok_requests_used INT,
            shopee_requests_used INT,
            shopee_signs_used INT,
            publish_total_used INT,
            top_actions JSONB
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            RETURN QUERY
            WITH ledger_agg AS (
                SELECT
                    l.usage_date,
                    l.user_id,
                    jsonb_agg(
                        jsonb_build_object(
                            'provider', l.provider,
                            'action', l.action,
                            'is_signed', l.is_signed,
                            'units', l.total_units
                        )
                        ORDER BY l.total_units DESC
                    ) AS top_actions
                FROM (
                    SELECT
                        al.usage_date,
                        al.user_id,
                        al.provider,
                        al.action,
                        al.is_signed,
                        SUM(al.units)::INT AS total_units
                    FROM api_usage_ledger al
                    WHERE al.usage_date BETWEEN p_date_from AND p_date_to
                      AND (p_target_user_id IS NULL OR al.user_id = p_target_user_id)
                    GROUP BY al.usage_date, al.user_id, al.provider, al.action, al.is_signed
                ) l
                GROUP BY l.usage_date, l.user_id
            )
            SELECT
                ud.usage_date,
                ud.user_id,
                u.email,
                u.plan_code,
                ud.tiktok_requests_used,
                ud.shopee_requests_used,
                ud.shopee_signs_used,
                ud.publish_total_used,
                COALESCE(la.top_actions, '[]'::jsonb) AS top_actions
            FROM usage_daily ud
            JOIN users u ON u.id = ud.user_id
            LEFT JOIN ledger_agg la
              ON la.usage_date = ud.usage_date
             AND la.user_id = ud.user_id
            WHERE ud.usage_date BETWEEN p_date_from AND p_date_to
              AND (p_target_user_id IS NULL OR ud.user_id = p_target_user_id)
            ORDER BY ud.usage_date DESC, (ud.tiktok_requests_used + ud.shopee_requests_used) DESC;
        END;
        $$;
        """
    )

    # Admin #14 (REPLACES admin_update_plan): admin_manage_plan (super_admin ONLY)
    op.execute(
        """
        CREATE FUNCTION admin_manage_plan(
            p_admin_id UUID,
            p_op TEXT,
            p_code TEXT,
            p_display_name TEXT DEFAULT NULL,
            p_max_shopee_accounts INT DEFAULT NULL,
            p_daily_publish_per_account INT DEFAULT NULL,
            p_daily_api_units_limit INT DEFAULT NULL,
            p_max_tiktok_channels INT DEFAULT NULL,
            p_max_desktop_devices INT DEFAULT NULL,
            p_price_vnd_monthly INT DEFAULT NULL,
            p_is_active BOOLEAN DEFAULT NULL,
            p_duration_days INT DEFAULT NULL,
            p_clear_duration BOOLEAN DEFAULT FALSE,
            p_fair_use_json JSONB DEFAULT NULL
        )
        RETURNS SETOF plans
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_op TEXT := lower(trim(COALESCE(p_op, '')));
            v_code TEXT := trim(COALESCE(p_code, ''));
            v_admin_role TEXT := NULL;
            v_free_days INT := NULL;
        BEGIN
            SELECT a_chk.role
            INTO v_admin_role
            FROM admin_users a_chk
            WHERE a_chk.id = p_admin_id
              AND a_chk.is_active = TRUE;

            IF v_admin_role IS NULL THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            IF v_admin_role <> 'super_admin' THEN
                RAISE EXCEPTION 'super_admin_required';
            END IF;

            IF v_op NOT IN ('create', 'update', 'delete') OR v_code = '' THEN
                RAISE EXCEPTION 'invalid_plan_limits';
            END IF;

            IF v_op = 'delete' THEN
                IF v_code = 'free' THEN
                    RAISE EXCEPTION 'cannot_delete_default_plan';
                END IF;

                SELECT duration_days
                INTO v_free_days
                FROM plans
                WHERE code = 'free';

                UPDATE users
                SET plan_code = 'free',
                    plan_expires_at = CASE
                        WHEN v_free_days IS NOT NULL AND v_free_days > 0
                            THEN NOW() + make_interval(days => v_free_days)
                        ELSE NULL
                    END,
                    updated_at = NOW()
                WHERE plan_code = v_code;

                RETURN QUERY
                DELETE FROM plans
                WHERE code = v_code
                RETURNING *;
                RETURN;
            END IF;

            IF (p_max_shopee_accounts IS NOT NULL AND p_max_shopee_accounts <= 0)
               OR (p_daily_publish_per_account IS NOT NULL AND p_daily_publish_per_account <= 0)
               OR (p_daily_api_units_limit IS NOT NULL AND p_daily_api_units_limit <= 0)
               OR (p_max_tiktok_channels IS NOT NULL AND p_max_tiktok_channels <= 0)
               OR (p_max_desktop_devices IS NOT NULL AND p_max_desktop_devices <= 0)
               OR (p_price_vnd_monthly IS NOT NULL AND p_price_vnd_monthly < 0)
               OR (p_duration_days IS NOT NULL AND p_duration_days < 0)
            THEN
                RAISE EXCEPTION 'invalid_plan_limits';
            END IF;

            IF v_op = 'create' THEN
                IF p_display_name IS NULL OR length(trim(p_display_name)) = 0
                   OR p_max_shopee_accounts IS NULL
                   OR p_daily_publish_per_account IS NULL
                   OR p_daily_api_units_limit IS NULL
                   OR p_max_tiktok_channels IS NULL
                   OR p_max_desktop_devices IS NULL
                THEN
                    RAISE EXCEPTION 'invalid_plan_limits';
                END IF;

                IF EXISTS (SELECT 1 FROM plans WHERE code = v_code) THEN
                    RAISE EXCEPTION 'plan_already_exists';
                END IF;

                RETURN QUERY
                INSERT INTO plans (
                    code,
                    display_name,
                    max_shopee_accounts,
                    daily_publish_per_account,
                    daily_api_units_limit,
                    max_tiktok_channels,
                    max_desktop_devices,
                    duration_days,
                    price_vnd_monthly,
                    is_active,
                    fair_use_json,
                    updated_at
                )
                VALUES (
                    v_code,
                    trim(p_display_name),
                    p_max_shopee_accounts,
                    p_daily_publish_per_account,
                    p_daily_api_units_limit,
                    p_max_tiktok_channels,
                    p_max_desktop_devices,
                    CASE WHEN p_duration_days IS NOT NULL AND p_duration_days > 0 THEN p_duration_days ELSE NULL END,
                    COALESCE(p_price_vnd_monthly, 0),
                    COALESCE(p_is_active, TRUE),
                    jsonb_strip_nulls(COALESCE(p_fair_use_json, '{}'::jsonb) - 'duration_days'),
                    NOW()
                )
                RETURNING *;
                RETURN;
            END IF;

            IF p_display_name IS NOT NULL AND length(trim(p_display_name)) = 0 THEN
                RAISE EXCEPTION 'invalid_plan_limits';
            END IF;

            RETURN QUERY
            UPDATE plans
            SET display_name = COALESCE(NULLIF(trim(p_display_name), ''), display_name),
                max_shopee_accounts = COALESCE(p_max_shopee_accounts, max_shopee_accounts),
                daily_publish_per_account = COALESCE(p_daily_publish_per_account, daily_publish_per_account),
                daily_api_units_limit = COALESCE(p_daily_api_units_limit, daily_api_units_limit),
                max_tiktok_channels = COALESCE(p_max_tiktok_channels, max_tiktok_channels),
                max_desktop_devices = COALESCE(p_max_desktop_devices, max_desktop_devices),
                duration_days = CASE
                    WHEN COALESCE(p_clear_duration, FALSE) OR p_duration_days = 0 THEN NULL
                    WHEN p_duration_days IS NOT NULL THEN p_duration_days
                    ELSE duration_days
                END,
                price_vnd_monthly = COALESCE(p_price_vnd_monthly, price_vnd_monthly),
                is_active = COALESCE(p_is_active, is_active),
                fair_use_json = CASE
                    WHEN p_fair_use_json IS NOT NULL
                        THEN jsonb_strip_nulls((COALESCE(fair_use_json, '{}'::jsonb) || p_fair_use_json) - 'duration_days')
                    ELSE fair_use_json
                END,
                updated_at = NOW()
            WHERE code = v_code
            RETURNING *;
        END;
        $$;
        """
    )

    # Admin #15 (NEW): admin_revoke_customer_sessions
    op.execute(
        """
        CREATE FUNCTION admin_revoke_customer_sessions(
            p_admin_id UUID,
            p_customer_id UUID
        )
        RETURNS INT
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_revoked INT := 0;
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            UPDATE user_sessions
            SET revoked_at = NOW(),
                rotated_at = NULL
            WHERE user_id = p_customer_id
              AND (revoked_at IS NULL OR rotated_at IS NOT NULL);
            GET DIAGNOSTICS v_revoked = ROW_COUNT;

            RETURN v_revoked;
        END;
        $$;
        """
    )

    # Admin #16 (NEW): admin_release_shopee_uid (atomic registry + archive accounts + cancel jobs)
    op.execute(
        """
        CREATE FUNCTION admin_release_shopee_uid(
            p_admin_id UUID,
            p_spc_u TEXT,
            p_clear_cooldown BOOLEAN DEFAULT TRUE
        )
        RETURNS TABLE(
            spc_u TEXT,
            device_profile_name TEXT,
            released_from_user_id UUID,
            accounts_archived INT,
            jobs_cancelled INT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_uid TEXT := trim(COALESCE(p_spc_u, ''));
            v_reg shopee_uid_registry%ROWTYPE;
            v_old_owner UUID;
            v_acc_ids UUID[];
            v_archived INT := 0;
            v_cancelled INT := 0;
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            SELECT *
            INTO v_reg
            FROM shopee_uid_registry r
            WHERE r.spc_u = v_uid
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            v_old_owner := v_reg.owner_user_id;

            IF v_old_owner IS NOT NULL THEN
                SELECT ARRAY_AGG(sa.id)
                INTO v_acc_ids
                FROM shopee_accounts sa
                WHERE sa.user_id = v_old_owner
                  AND sa.spc_u = v_uid
                  AND sa.archived_at IS NULL;

                IF v_acc_ids IS NOT NULL AND array_length(v_acc_ids, 1) > 0 THEN
                    UPDATE shopee_accounts sa
                    SET archived_at = NOW(),
                        enabled = FALSE,
                        updated_at = NOW()
                    WHERE sa.id = ANY(v_acc_ids);
                    GET DIAGNOSTICS v_archived = ROW_COUNT;

                    WITH cancelled_jobs AS (
                        UPDATE publish_jobs pj
                        SET status = 'CANCELLED',
                            lease_token = NULL,
                            lease_expires_at = NULL,
                            error_code = 'ADMIN_UID_RELEASED',
                            error_message = 'Tài khoản Shopee đã được quản trị viên mở khóa UID.',
                            updated_at = NOW()
                        WHERE pj.user_id = v_old_owner
                          AND pj.account_id = ANY(v_acc_ids)
                          AND pj.status IN ('QUEUED', 'SCHEDULED', 'PREPARING_MIX', 'READY', 'RETRY_WAIT')
                        RETURNING pj.id, pj.user_id, pj.checkpoint
                    ),
                    inserted_transitions AS (
                        INSERT INTO publish_job_transitions (
                            user_id, job_id, from_status, to_status, checkpoint, note
                        )
                        SELECT
                            cj.user_id,
                            cj.id,
                            'PENDING',
                            'CANCELLED',
                            COALESCE(cj.checkpoint, ''),
                            'Cancelled by admin_release_shopee_uid'
                        FROM cancelled_jobs cj
                        RETURNING id
                    )
                    SELECT COUNT(*)::INT INTO v_cancelled FROM cancelled_jobs;
                END IF;
            END IF;

            UPDATE shopee_uid_registry r
            SET last_owner_user_id = COALESCE(v_old_owner, r.last_owner_user_id),
                owner_user_id = NULL,
                unbound_at = NOW(),
                cooldown_until = CASE WHEN COALESCE(p_clear_cooldown, TRUE) THEN NULL ELSE r.cooldown_until END,
                updated_at = NOW()
            WHERE r.spc_u = v_uid;

            RETURN QUERY
            SELECT
                v_reg.spc_u,
                v_reg.device_profile_name,
                v_old_owner,
                v_archived,
                v_cancelled;
        END;
        $$;
        """
    )

    # Admin #17 (NEW): admin_record_customer_notice
    op.execute(
        """
        CREATE FUNCTION admin_record_customer_notice(
            p_admin_id UUID,
            p_customer_id UUID,
            p_area TEXT,
            p_action_status TEXT,
            p_message TEXT,
            p_level TEXT DEFAULT 'INFO'
        )
        RETURNS BIGINT
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_event_id BIGINT;
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM admin_users a_chk
                WHERE a_chk.id = p_admin_id
                  AND a_chk.is_active = TRUE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            INSERT INTO activity_events (user_id, level, area, action_status, message)
            VALUES (
                p_customer_id,
                COALESCE(NULLIF(trim(p_level), ''), 'INFO'),
                COALESCE(trim(p_area), 'system'),
                COALESCE(trim(p_action_status), 'ADMIN_UPDATED'),
                COALESCE(p_message, '')
            )
            RETURNING id INTO v_event_id;

            RETURN v_event_id;
        END;
        $$;
        """
    )

    # =========================================================================
    # 4. DROP users.role WITHOUT DELETING ANY USER ROW (DECISION 2B)
    # =========================================================================
    op.execute(
        """
        ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
        ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role;
        ALTER TABLE users DROP COLUMN IF EXISTS role;
        """
    )

    # =========================================================================
    # 5. STRICT LEAST-PRIVILEGE GRANT / REVOKE MATRIX FOR svs_app
    # =========================================================================
    op.execute(
        """
        REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                -- admin_audit_logs: STRICT APPEND-ONLY (SELECT, INSERT ONLY)
                REVOKE ALL ON TABLE admin_audit_logs FROM svs_app;
                GRANT SELECT, INSERT ON TABLE admin_audit_logs TO svs_app;
                GRANT USAGE, SELECT ON SEQUENCE admin_audit_logs_id_seq TO svs_app;

                -- admin_users: NO HARD DELETE
                REVOKE ALL ON TABLE admin_users FROM svs_app;
                GRANT SELECT, INSERT, UPDATE ON TABLE admin_users TO svs_app;

                -- admin_sessions: FULL LIFECYCLE
                REVOKE ALL ON TABLE admin_sessions FROM svs_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE admin_sessions TO svs_app;

                -- Helper + all 17 SECURITY DEFINER functions
                GRANT EXECUTE ON FUNCTION unaccent_vi(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION lookup_user_session_by_hash(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION authenticate_desktop_device(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION get_runnable_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_running_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_background_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION cleanup_expired_records() TO svs_app;
                GRANT EXECUTE ON FUNCTION reset_all_desktop_devices_offline() TO svs_app;
                GRANT EXECUTE ON FUNCTION get_due_publish_campaigns(DATE) TO svs_app;
                GRANT EXECUTE ON FUNCTION get_users_for_disk_gc() TO svs_app;

                GRANT EXECUTE ON FUNCTION admin_list_users_overview(UUID, DATE, TEXT, INT, INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_get_customer_workspace(UUID, UUID, DATE) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_list_global_shopee_accounts(UUID, TEXT, TEXT, INT, INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_get_usage_summary(UUID, DATE, DATE, UUID) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_manage_plan(UUID, TEXT, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, INT, BOOLEAN, JSONB) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_revoke_customer_sessions(UUID, UUID) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_release_shopee_uid(UUID, TEXT, BOOLEAN) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_record_customer_notice(UUID, UUID, TEXT, TEXT, TEXT, TEXT) TO svs_app;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    # 1. Restore users.role and drop suspended_reason
    op.execute(
        """
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'user'
            CHECK (role IN ('user', 'admin'));
        ALTER TABLE users
            DROP COLUMN IF EXISTS suspended_reason;
        """
    )

    # 2. Restore plans.extra_limits_json (merging duration_days back into JSONB)
    op.execute(
        """
        ALTER TABLE plans
            RENAME COLUMN fair_use_json TO extra_limits_json;

        UPDATE plans
        SET extra_limits_json = CASE
            WHEN duration_days IS NOT NULL AND duration_days > 0
                THEN COALESCE(extra_limits_json, '{}'::jsonb) || jsonb_build_object('duration_days', duration_days)
            ELSE COALESCE(extra_limits_json, '{}'::jsonb)
        END;

        ALTER TABLE plans
            DROP COLUMN IF EXISTS duration_days,
            DROP COLUMN IF EXISTS updated_at;
        """
    )

    # 3. Revert additive schema columns & constraints
    op.execute(
        """
        DROP INDEX IF EXISTS ix_tiktok_videos_user_mix_status;
        ALTER TABLE publish_jobs DROP CONSTRAINT IF EXISTS fk_publish_jobs_preset;
        ALTER TABLE publish_jobs
            DROP COLUMN IF EXISTS preset_id,
            DROP COLUMN IF EXISTS target_machine_id;
        ALTER TABLE publish_campaigns
            DROP COLUMN IF EXISTS last_scheduled_date;
        ALTER TABLE mix_presets DROP CONSTRAINT IF EXISTS uq_mix_presets_user_id;
        """
    )

    # 4. Drop 005 functions and restore 001/003 function signatures
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_record_customer_notice(UUID, UUID, TEXT, TEXT, TEXT, TEXT);
        DROP FUNCTION IF EXISTS admin_release_shopee_uid(UUID, TEXT, BOOLEAN);
        DROP FUNCTION IF EXISTS admin_revoke_customer_sessions(UUID, UUID);
        DROP FUNCTION IF EXISTS admin_manage_plan(UUID, TEXT, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, INT, BOOLEAN, JSONB);
        DROP FUNCTION IF EXISTS admin_get_usage_summary(UUID, DATE, DATE, UUID);
        DROP FUNCTION IF EXISTS admin_list_global_shopee_accounts(UUID, TEXT, TEXT, INT, INT);
        DROP FUNCTION IF EXISTS admin_get_customer_workspace(UUID, UUID, DATE);
        DROP FUNCTION IF EXISTS admin_list_users_overview(UUID, DATE, TEXT, INT, INT);
        DROP FUNCTION IF EXISTS get_users_for_disk_gc();
        DROP FUNCTION IF EXISTS get_due_publish_campaigns(DATE);
        DROP FUNCTION IF EXISTS recover_stale_background_jobs(INT);
        DROP FUNCTION IF EXISTS recover_stale_running_publish_jobs(INT);
        DROP FUNCTION IF EXISTS get_runnable_publish_jobs(INT);
        """
    )

    # Restore 001/003 Core + Admin functions
    op.execute(
        """
        CREATE FUNCTION get_runnable_publish_jobs(max_rows INT DEFAULT 10)
        RETURNS TABLE(id UUID, user_id UUID)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            RETURN QUERY
            WITH per_account AS (
                SELECT DISTINCT ON (p.user_id, p.account_id)
                    p.id,
                    COALESCE(p.scheduled_at, p.created_at) AS due_at
                FROM publish_jobs p
                JOIN users u ON u.id = p.user_id AND u.is_suspended = FALSE
                JOIN shopee_accounts a ON a.id = p.account_id AND a.archived_at IS NULL AND a.enabled = TRUE
                WHERE (
                    (p.status = 'SCHEDULED' AND (p.scheduled_at IS NULL OR p.scheduled_at <= NOW()))
                    OR (p.status = 'READY' AND (p.lease_expires_at IS NULL OR p.lease_expires_at <= NOW()))
                    OR (p.status = 'RETRY_WAIT' AND p.checkpoint = 'CLAIMED' AND p.attempt_count < 3 AND (p.next_retry_at IS NULL OR p.next_retry_at <= NOW()))
                )
                  AND NOT EXISTS (
                      SELECT 1 FROM publish_jobs r
                      WHERE r.user_id = p.user_id AND r.account_id = p.account_id
                        AND (r.status = 'RUNNING' OR (r.status = 'READY' AND r.lease_expires_at IS NOT NULL AND r.lease_expires_at > NOW()))
                  )
                ORDER BY p.user_id, p.account_id, COALESCE(p.scheduled_at, p.created_at) ASC, p.created_at ASC, p.id ASC
            ),
            eligible AS (
                SELECT p.id
                FROM publish_jobs p
                JOIN per_account pa ON pa.id = p.id
                ORDER BY pa.due_at ASC, p.created_at ASC, p.id ASC
                LIMIT GREATEST(COALESCE(max_rows, 10), 1)
                FOR UPDATE OF p SKIP LOCKED
            )
            UPDATE publish_jobs pj
            SET status = 'READY',
                lease_expires_at = NOW() + INTERVAL '120 seconds',
                updated_at = NOW()
            FROM eligible e
            WHERE pj.id = e.id
            RETURNING pj.id, pj.user_id;
        END;
        $$;

        CREATE FUNCTION recover_stale_running_publish_jobs(stale_minutes INT DEFAULT 15)
        RETURNS INT
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_retry_count INT := 0;
            v_unknown_count INT := 0;
            v_failed_count INT := 0;
            v_cutoff TIMESTAMPTZ := NOW() - make_interval(mins => GREATEST(COALESCE(stale_minutes, 15), 1));
        BEGIN
            UPDATE publish_jobs
            SET status = 'RETRY_WAIT', next_retry_at = NOW() + INTERVAL '1 minute', lease_token = NULL, lease_expires_at = NULL, updated_at = NOW()
            WHERE status = 'RUNNING' AND ((lease_expires_at IS NOT NULL AND lease_expires_at < NOW()) OR (lease_expires_at IS NULL AND updated_at < v_cutoff)) AND checkpoint = 'CLAIMED' AND attempt_count < 3;
            GET DIAGNOSTICS v_retry_count = ROW_COUNT;

            UPDATE publish_jobs
            SET status = 'FAILED', lease_token = NULL, lease_expires_at = NULL, error_code = COALESCE(NULLIF(error_code, ''), 'MAX_RETRIES_EXCEEDED'), updated_at = NOW()
            WHERE status = 'RUNNING' AND ((lease_expires_at IS NOT NULL AND lease_expires_at < NOW()) OR (lease_expires_at IS NULL AND updated_at < v_cutoff)) AND checkpoint = 'CLAIMED' AND attempt_count >= 3;
            GET DIAGNOSTICS v_failed_count = ROW_COUNT;

            UPDATE publish_jobs
            SET status = 'OUTCOME_UNKNOWN', lease_token = NULL, lease_expires_at = NULL, error_code = COALESCE(NULLIF(error_code, ''), 'LEASE_EXPIRED_AFTER_SIDE_EFFECT'), updated_at = NOW()
            WHERE status = 'RUNNING' AND ((lease_expires_at IS NOT NULL AND lease_expires_at < NOW()) OR (lease_expires_at IS NULL AND updated_at < v_cutoff)) AND checkpoint <> 'CLAIMED';
            GET DIAGNOSTICS v_unknown_count = ROW_COUNT;

            RETURN v_retry_count + v_failed_count + v_unknown_count;
        END;
        $$;

        CREATE FUNCTION recover_stale_background_jobs(stale_minutes INT DEFAULT 30)
        RETURNS TABLE(render_recovered INT, preparing_mix_recovered INT)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_render INT := 0;
            v_mix INT := 0;
            v_cutoff TIMESTAMPTZ := NOW() - make_interval(mins => GREATEST(COALESCE(stale_minutes, 30), 1));
        BEGIN
            WITH failed_renders AS (
                UPDATE render_jobs SET status = 'FAILED', error = COALESCE(NULLIF(error, ''), 'RENDER_INTERRUPTED'), updated_at = NOW()
                WHERE status IN ('QUEUED', 'RUNNING') AND updated_at < v_cutoff
                RETURNING user_id, video_id
            ),
            sync_videos AS (
                UPDATE tiktok_videos tv SET mix_status = 'FAILED', updated_at = NOW()
                FROM failed_renders fr WHERE tv.user_id = fr.user_id AND tv.video_id = fr.video_id
            )
            SELECT COUNT(*)::INT INTO v_render FROM failed_renders;

            UPDATE publish_jobs SET status = 'FAILED', error_code = 'PREPARE_INTERRUPTED', updated_at = NOW()
            WHERE status = 'PREPARING_MIX' AND updated_at < v_cutoff;
            GET DIAGNOSTICS v_mix = ROW_COUNT;

            RETURN QUERY SELECT v_render, v_mix;
        END;
        $$;

        CREATE OR REPLACE FUNCTION cleanup_expired_records()
        RETURNS JSONB
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_sessions INT := 0;
            v_tokens INT := 0;
            v_events INT := 0;
            v_ledger INT := 0;
        BEGIN
            DELETE FROM user_sessions WHERE expires_at < NOW() - INTERVAL '1 day' OR (revoked_at IS NOT NULL AND revoked_at < NOW() - INTERVAL '7 days');
            GET DIAGNOSTICS v_sessions = ROW_COUNT;
            DELETE FROM email_tokens WHERE expires_at < NOW() - INTERVAL '1 day';
            GET DIAGNOSTICS v_tokens = ROW_COUNT;
            DELETE FROM activity_events WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_events = ROW_COUNT;
            DELETE FROM api_usage_ledger WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_ledger = ROW_COUNT;
            RETURN jsonb_build_object('user_sessions', v_sessions, 'email_tokens', v_tokens, 'activity_events', v_events, 'api_usage_ledger', v_ledger);
        END;
        $$;

        CREATE FUNCTION admin_list_users_overview(
            p_admin_user_id UUID, p_usage_date DATE, p_search TEXT DEFAULT '', p_limit INT DEFAULT 50, p_offset INT DEFAULT 0
        )
        RETURNS TABLE(
            id UUID, email TEXT, name TEXT, role TEXT, email_verified BOOLEAN,
            plan_code TEXT, plan_display_name TEXT, plan_expires_at TIMESTAMPTZ,
            is_suspended BOOLEAN, created_at TIMESTAMPTZ, shopee_accounts_count BIGINT,
            tiktok_requests_used INT, shopee_requests_used INT, shopee_signs_used INT,
            publish_total_used INT, daily_api_units_limit INT, total_count BIGINT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE v_search TEXT := COALESCE(trim(p_search), '');
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM users u_chk WHERE u_chk.id = p_admin_user_id AND u_chk.role = 'admin' AND u_chk.is_suspended = FALSE) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;
            RETURN QUERY
            WITH filtered AS (SELECT u.id FROM users u WHERE v_search = '' OR u.email ILIKE '%' || v_search || '%' OR u.name ILIKE '%' || v_search || '%'),
                 counted AS (SELECT COUNT(*)::BIGINT AS cnt FROM filtered)
            SELECT u.id, u.email, u.name, u.role, u.email_verified, u.plan_code, pl.display_name, u.plan_expires_at,
                   u.is_suspended, u.created_at, COALESCE(acc.cnt, 0)::BIGINT,
                   COALESCE(ud.tiktok_requests_used, 0)::INT, COALESCE(ud.shopee_requests_used, 0)::INT,
                   COALESCE(ud.shopee_signs_used, 0)::INT, COALESCE(ud.publish_total_used, 0)::INT,
                   pl.daily_api_units_limit::INT, c.cnt
            FROM filtered f
            JOIN users u ON u.id = f.id
            JOIN plans pl ON pl.code = u.plan_code
            CROSS JOIN counted c
            LEFT JOIN (SELECT sa.user_id, COUNT(*)::BIGINT AS cnt FROM shopee_accounts sa WHERE sa.archived_at IS NULL GROUP BY sa.user_id) acc ON acc.user_id = u.id
            LEFT JOIN usage_daily ud ON ud.user_id = u.id AND ud.usage_date = p_usage_date
            ORDER BY u.created_at DESC
            LIMIT GREATEST(LEAST(COALESCE(p_limit, 50), 200), 1) OFFSET GREATEST(COALESCE(p_offset, 0), 0);
        END;
        $$;

        CREATE FUNCTION admin_get_usage_summary(
            p_admin_user_id UUID, p_date_from DATE, p_date_to DATE, p_target_user_id UUID DEFAULT NULL
        )
        RETURNS TABLE(
            usage_date DATE, user_id UUID, email TEXT, plan_code TEXT,
            tiktok_requests_used INT, shopee_requests_used INT, shopee_signs_used INT,
            publish_total_used INT, top_actions JSONB
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM users u_chk WHERE u_chk.id = p_admin_user_id AND u_chk.role = 'admin' AND u_chk.is_suspended = FALSE) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;
            RETURN QUERY
            WITH ledger_agg AS (
                SELECT
                    l.usage_date,
                    l.user_id,
                    jsonb_agg(
                        jsonb_build_object(
                            'provider', l.provider,
                            'action', l.action,
                            'is_signed', l.is_signed,
                            'units', l.total_units
                        )
                        ORDER BY l.total_units DESC
                    ) AS top_actions
                FROM (
                    SELECT
                        al.usage_date,
                        al.user_id,
                        al.provider,
                        al.action,
                        al.is_signed,
                        SUM(al.units)::INT AS total_units
                    FROM api_usage_ledger al
                    WHERE al.usage_date BETWEEN p_date_from AND p_date_to
                      AND (p_target_user_id IS NULL OR al.user_id = p_target_user_id)
                    GROUP BY al.usage_date, al.user_id, al.provider, al.action, al.is_signed
                ) l
                GROUP BY l.usage_date, l.user_id
            )
            SELECT ud.usage_date, ud.user_id, u.email, u.plan_code,
                   ud.tiktok_requests_used, ud.shopee_requests_used, ud.shopee_signs_used, ud.publish_total_used,
                   COALESCE(la.top_actions, '[]'::jsonb) AS top_actions
            FROM usage_daily ud
            JOIN users u ON u.id = ud.user_id
            LEFT JOIN ledger_agg la
              ON la.usage_date = ud.usage_date
             AND la.user_id = ud.user_id
            WHERE ud.usage_date BETWEEN p_date_from AND p_date_to
              AND (p_target_user_id IS NULL OR ud.user_id = p_target_user_id)
            ORDER BY ud.usage_date DESC, (ud.tiktok_requests_used + ud.shopee_requests_used) DESC;
        END;
        $$;

        CREATE FUNCTION admin_update_plan(
            p_admin_user_id UUID, p_code TEXT, p_display_name TEXT DEFAULT NULL,
            p_max_shopee_accounts INT DEFAULT NULL, p_daily_publish_per_account INT DEFAULT NULL,
            p_daily_api_units_limit INT DEFAULT NULL, p_max_tiktok_channels INT DEFAULT NULL,
            p_max_desktop_devices INT DEFAULT NULL, p_price_vnd_monthly INT DEFAULT NULL,
            p_is_active BOOLEAN DEFAULT NULL, p_extra_limits_json JSONB DEFAULT NULL,
            p_create_if_missing BOOLEAN DEFAULT FALSE, p_delete_plan BOOLEAN DEFAULT FALSE
        )
        RETURNS SETOF plans
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_code TEXT := trim(COALESCE(p_code, ''));
            v_free_days INT := NULL;
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM users u_chk WHERE u_chk.id = p_admin_user_id AND u_chk.role = 'admin' AND u_chk.is_suspended = FALSE) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;
            IF COALESCE(p_delete_plan, FALSE) THEN
                IF v_code = '' THEN RAISE EXCEPTION 'invalid_plan_limits'; END IF;
                IF v_code = 'free' THEN RAISE EXCEPTION 'cannot_delete_default_plan'; END IF;
                SELECT NULLIF((extra_limits_json->>'duration_days')::INT, 0) INTO v_free_days FROM plans WHERE code = 'free';
                UPDATE users
                SET plan_code = 'free',
                    plan_expires_at = CASE WHEN v_free_days IS NOT NULL AND v_free_days > 0 THEN NOW() + make_interval(days => v_free_days) ELSE NULL END,
                    updated_at = NOW()
                WHERE plan_code = v_code;
                RETURN QUERY DELETE FROM plans WHERE code = v_code RETURNING *;
                RETURN;
            END IF;
            IF (p_max_shopee_accounts IS NOT NULL AND p_max_shopee_accounts <= 0)
               OR (p_daily_publish_per_account IS NOT NULL AND p_daily_publish_per_account <= 0)
               OR (p_daily_api_units_limit IS NOT NULL AND p_daily_api_units_limit <= 0)
               OR (p_max_tiktok_channels IS NOT NULL AND p_max_tiktok_channels <= 0)
               OR (p_max_desktop_devices IS NOT NULL AND p_max_desktop_devices <= 0)
               OR (p_price_vnd_monthly IS NOT NULL AND p_price_vnd_monthly < 0)
            THEN
                RAISE EXCEPTION 'invalid_plan_limits';
            END IF;
            IF COALESCE(p_create_if_missing, FALSE) THEN
                IF v_code = '' OR p_display_name IS NULL OR length(trim(p_display_name)) = 0
                   OR p_max_shopee_accounts IS NULL OR p_daily_publish_per_account IS NULL
                   OR p_daily_api_units_limit IS NULL OR p_max_tiktok_channels IS NULL
                   OR p_max_desktop_devices IS NULL
                THEN
                    RAISE EXCEPTION 'invalid_plan_limits';
                END IF;
                IF EXISTS (SELECT 1 FROM plans WHERE code = v_code) THEN
                    RAISE EXCEPTION 'plan_already_exists';
                END IF;
                RETURN QUERY
                INSERT INTO plans (
                    code, display_name, max_shopee_accounts, daily_publish_per_account,
                    daily_api_units_limit, max_tiktok_channels, max_desktop_devices,
                    price_vnd_monthly, is_active, extra_limits_json
                )
                VALUES (
                    v_code, trim(p_display_name), p_max_shopee_accounts, p_daily_publish_per_account,
                    p_daily_api_units_limit, p_max_tiktok_channels, p_max_desktop_devices,
                    COALESCE(p_price_vnd_monthly, 0), COALESCE(p_is_active, TRUE),
                    jsonb_strip_nulls(COALESCE(p_extra_limits_json, '{}'::jsonb))
                )
                RETURNING *;
                RETURN;
            END IF;
            RETURN QUERY
            UPDATE plans
            SET display_name = COALESCE(p_display_name, display_name),
                max_shopee_accounts = COALESCE(p_max_shopee_accounts, max_shopee_accounts),
                daily_publish_per_account = COALESCE(p_daily_publish_per_account, daily_publish_per_account),
                daily_api_units_limit = COALESCE(p_daily_api_units_limit, daily_api_units_limit),
                max_tiktok_channels = COALESCE(p_max_tiktok_channels, max_tiktok_channels),
                max_desktop_devices = COALESCE(p_max_desktop_devices, max_desktop_devices),
                price_vnd_monthly = COALESCE(p_price_vnd_monthly, price_vnd_monthly),
                is_active = COALESCE(p_is_active, is_active),
                extra_limits_json = CASE
                    WHEN p_extra_limits_json IS NOT NULL
                        THEN jsonb_strip_nulls(COALESCE(extra_limits_json, '{}'::jsonb) || p_extra_limits_json)
                    ELSE extra_limits_json
                END
            WHERE code = v_code
            RETURNING *;
        END;
        $$;

        REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                GRANT EXECUTE ON FUNCTION get_runnable_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_running_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_background_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION cleanup_expired_records() TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_list_users_overview(UUID, DATE, TEXT, INT, INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_get_usage_summary(UUID, DATE, DATE, UUID) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN, BOOLEAN) TO svs_app;
            END IF;
        END $$;
        """
    )

    # 5. Drop 3 Admin tables
    op.execute(
        """
        DROP TABLE IF EXISTS admin_audit_logs CASCADE;
        DROP TABLE IF EXISTS admin_sessions CASCADE;
        DROP TABLE IF EXISTS admin_users CASCADE;
        """
    )
