"""Add plans.extra_limits_json and users.custom_limits_json for Wave 8 Fair-Use & custom overrides.

Revision ID: 002_plans_fairuse_overrides
Revises: 001_initial_v3_schema
Create Date: 2026-12-03 09:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "002_plans_fairuse_overrides"
down_revision: str | Sequence[str] | None = "001_initial_v3_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE plans
        ADD COLUMN IF NOT EXISTS extra_limits_json JSONB NOT NULL DEFAULT '{}'::jsonb;
        """
    )
    op.execute(
        """
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS custom_limits_json JSONB NOT NULL DEFAULT '{}'::jsonb;
        """
    )

    op.execute(
        """
        UPDATE plans
        SET extra_limits_json = '{"max_new_channels_per_day": 3, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 10}'::jsonb
        WHERE code = 'free';
        """
    )
    op.execute(
        """
        UPDATE plans
        SET extra_limits_json = '{"max_new_channels_per_day": 10, "tiktok_crawl_cooldown_sec": 180, "tiktok_crawls_per_hour": 20}'::jsonb
        WHERE code = 'vip1';
        """
    )
    op.execute(
        """
        UPDATE plans
        SET extra_limits_json = '{"max_new_channels_per_day": 25, "tiktok_crawl_cooldown_sec": 120, "tiktok_crawls_per_hour": 40}'::jsonb
        WHERE code = 'vip2';
        """
    )
    op.execute(
        """
        UPDATE plans
        SET extra_limits_json = '{"max_new_channels_per_day": 50, "tiktok_crawl_cooldown_sec": 60, "tiktok_crawls_per_hour": 60}'::jsonb
        WHERE code = 'vip3';
        """
    )

    # Extend existing SECURITY DEFINER `admin_update_plan` in place (keeps exact count = 10 SECURITY DEFINER functions
    # and keeps `plans` SELECT-only for `svs_app` while supporting Fair-Use JSONB & creating new plans).
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN);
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
                    trim(p_code),
                    trim(p_display_name),
                    p_max_shopee_accounts,
                    p_daily_publish_per_account,
                    p_daily_api_units_limit,
                    p_max_tiktok_channels,
                    p_max_desktop_devices,
                    COALESCE(p_price_vnd_monthly, 0),
                    COALESCE(p_is_active, TRUE),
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


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN, JSONB, BOOLEAN);
        """
    )
    op.execute(
        """
        ALTER TABLE users DROP COLUMN IF EXISTS custom_limits_json;
        """
    )
    op.execute(
        """
        ALTER TABLE plans DROP COLUMN IF EXISTS extra_limits_json;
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
            p_is_active BOOLEAN DEFAULT NULL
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

            RETURN QUERY
            UPDATE plans
            SET display_name = COALESCE(p_display_name, display_name),
                max_shopee_accounts = COALESCE(p_max_shopee_accounts, max_shopee_accounts),
                daily_publish_per_account = COALESCE(p_daily_publish_per_account, daily_publish_per_account),
                daily_api_units_limit = COALESCE(p_daily_api_units_limit, daily_api_units_limit),
                max_tiktok_channels = COALESCE(p_max_tiktok_channels, max_tiktok_channels),
                max_desktop_devices = COALESCE(p_max_desktop_devices, max_desktop_devices),
                price_vnd_monthly = COALESCE(p_price_vnd_monthly, price_vnd_monthly),
                is_active = COALESCE(p_is_active, is_active)
            WHERE code = p_code
            RETURNING *;
        END;
        $$;
        """
    )
    op.execute(
        """
        REVOKE EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN) FROM PUBLIC;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                GRANT EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN) TO svs_app;
            END IF;
        END $$;
        """
    )
