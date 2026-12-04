"""Consolidate plans to single Free plan, add plan duration_days & delete support in admin_update_plan.

Revision ID: 003_free_plan_duration
Revises: 002_plans_fairuse_overrides
Create Date: 2026-12-03 15:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "003_free_plan_duration"
down_revision: str | Sequence[str] | None = "002_plans_fairuse_overrides"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Upgrade `free` plan to carry full workspace limits + default 30-day duration
    op.execute(
        """
        UPDATE plans
        SET display_name = 'Free',
            max_shopee_accounts = 10,
            daily_publish_per_account = 50,
            daily_api_units_limit = 5000,
            max_tiktok_channels = 100,
            max_desktop_devices = 5,
            price_vnd_monthly = 0,
            is_active = TRUE,
            extra_limits_json = '{"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60, "duration_days": 30}'::jsonb
        WHERE code = 'free';
        """
    )

    # 2. Reassign all existing users on legacy VIP plans to `free` with 30-day window if previously unset
    op.execute(
        """
        UPDATE users
        SET plan_code = 'free',
            plan_expires_at = COALESCE(plan_expires_at, NOW() + INTERVAL '30 days'),
            updated_at = NOW()
        WHERE plan_code IN ('vip1', 'vip2', 'vip3');
        """
    )

    # 3. Remove legacy VIP plans so only `free` remains by default
    op.execute(
        """
        DELETE FROM plans
        WHERE code IN ('vip1', 'vip2', 'vip3');
        """
    )

    # 4. Extend SECURITY DEFINER `admin_update_plan` in place (keeps exact count = 10 SECURITY DEFINER functions)
    #    to support Create (`p_create_if_missing`), Update (with `jsonb_strip_nulls` so `duration_days: null` clears cleanly),
    #    and safe Delete (`p_delete_plan`) that blocks deleting `free` and reassigns affected users back to `free`.
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN);
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_update_plan(
            p_admin_user_id UUID,
            p_code TEXT,
            p_display_name TEXT DEFAULT NULL,
            p_max_shopee_accounts INT DEFAULT NULL,
            p_daily_publish_per_account INT DEFAULT NULL,
            p_daily_api_units_limit INT DEFAULT NULL,
            p_max_tiktok_channels INT DEFAULT NULL,
            p_max_desktop_devices INT DEFAULT NULL,
            p_price_vnd_monthly INT DEFAULT NULL,
            p_is_active BOOLEAN DEFAULT NULL,
            p_extra_limits_json JSONB DEFAULT NULL,
            p_create_if_missing BOOLEAN DEFAULT FALSE,
            p_delete_plan BOOLEAN DEFAULT FALSE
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
            IF NOT EXISTS (
                SELECT 1
                FROM users u_chk
                WHERE u_chk.id = p_admin_user_id
                  AND u_chk.role = 'admin'
                  AND u_chk.is_suspended = FALSE
            ) THEN
                RAISE EXCEPTION 'admin_required';
            END IF;

            IF COALESCE(p_delete_plan, FALSE) THEN
                IF v_code = '' THEN
                    RAISE EXCEPTION 'invalid_plan_limits';
                END IF;
                IF v_code = 'free' THEN
                    RAISE EXCEPTION 'cannot_delete_default_plan';
                END IF;

                SELECT NULLIF((extra_limits_json->>'duration_days')::INT, 0)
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
            THEN
                RAISE EXCEPTION 'invalid_plan_limits';
            END IF;

            IF COALESCE(p_create_if_missing, FALSE) THEN
                IF v_code = ''
                   OR p_display_name IS NULL OR length(trim(p_display_name)) = 0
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
                    price_vnd_monthly,
                    is_active,
                    extra_limits_json
                )
                VALUES (
                    v_code,
                    trim(p_display_name),
                    p_max_shopee_accounts,
                    p_daily_publish_per_account,
                    p_daily_api_units_limit,
                    p_max_tiktok_channels,
                    p_max_desktop_devices,
                    COALESCE(p_price_vnd_monthly, 0),
                    COALESCE(p_is_active, TRUE),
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
        """
    )
    op.execute(
        """
        REVOKE EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN, BOOLEAN) FROM PUBLIC;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                GRANT EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN, BOOLEAN) TO svs_app;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN, BOOLEAN);
        """
    )
    op.execute(
        """
        INSERT INTO plans (
            code, display_name, max_shopee_accounts, daily_publish_per_account,
            daily_api_units_limit, max_tiktok_channels, max_desktop_devices,
            price_vnd_monthly, is_active, extra_limits_json
        )
        VALUES
            ('vip1', 'VIP 1', 2,  5,  200,  10, 2, 0, TRUE, '{"max_new_channels_per_day": 10, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 20}'::jsonb),
            ('vip2', 'VIP 2', 3, 50, 1000,  30, 3, 0, TRUE, '{"max_new_channels_per_day": 25, "tiktok_crawl_cooldown_sec": 120, "tiktok_crawls_per_hour": 40}'::jsonb),
            ('vip3', 'VIP 3', 10, 50, 5000, 100, 5, 0, TRUE, '{"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60}'::jsonb)
        ON CONFLICT (code) DO NOTHING;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_update_plan(
            p_admin_user_id UUID,
            p_code TEXT,
            p_display_name TEXT DEFAULT NULL,
            p_max_shopee_accounts INT DEFAULT NULL,
            p_daily_publish_per_account INT DEFAULT NULL,
            p_daily_api_units_limit INT DEFAULT NULL,
            p_max_tiktok_channels INT DEFAULT NULL,
            p_max_desktop_devices INT DEFAULT NULL,
            p_price_vnd_monthly INT DEFAULT NULL,
            p_is_active BOOLEAN DEFAULT NULL,
            p_extra_limits_json JSONB DEFAULT NULL,
            p_create_if_missing BOOLEAN DEFAULT FALSE
        )
        RETURNS SETOF plans
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM users u_chk
                WHERE u_chk.id = p_admin_user_id
                  AND u_chk.role = 'admin'
                  AND u_chk.is_suspended = FALSE
            ) THEN
                RAISE EXCEPTION 'admin_required';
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
                IF p_code IS NULL OR length(trim(p_code)) = 0
                   OR p_display_name IS NULL OR length(trim(p_display_name)) = 0
                   OR p_max_shopee_accounts IS NULL
                   OR p_daily_publish_per_account IS NULL
                   OR p_daily_api_units_limit IS NULL
                   OR p_max_tiktok_channels IS NULL
                   OR p_max_desktop_devices IS NULL
                THEN
                    RAISE EXCEPTION 'invalid_plan_limits';
                END IF;

                IF EXISTS (SELECT 1 FROM plans WHERE code = p_code) THEN
                    RAISE EXCEPTION 'plan_already_exists';
                END IF;

                RETURN QUERY
                INSERT INTO plans (
                    code, display_name, max_shopee_accounts, daily_publish_per_account,
                    daily_api_units_limit, max_tiktok_channels, max_desktop_devices,
                    price_vnd_monthly, is_active, extra_limits_json
                )
                VALUES (
                    trim(p_code), trim(p_display_name), p_max_shopee_accounts,
                    p_daily_publish_per_account, p_daily_api_units_limit,
                    p_max_tiktok_channels, p_max_desktop_devices,
                    COALESCE(p_price_vnd_monthly, 0), COALESCE(p_is_active, TRUE),
                    COALESCE(p_extra_limits_json, '{}'::jsonb)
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
                    WHEN p_extra_limits_json IS NOT NULL THEN COALESCE(extra_limits_json, '{}'::jsonb) || p_extra_limits_json
                    ELSE extra_limits_json
                END
            WHERE code = p_code
            RETURNING *;
        END;
        $$;
        """
    )
    op.execute(
        """
        REVOKE EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN) FROM PUBLIC;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                GRANT EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN) TO svs_app;
            END IF;
        END $$;
        """
    )
