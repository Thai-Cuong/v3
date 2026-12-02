"""Initial Shopee Video Studio V3 schema: 30 tables, 24 FORCE RLS, 10 SECURITY DEFINER, unaccent_vi, seed 4 plans.

Revision ID: 001_initial_v3_schema
Revises:
Create Date: 2026-12-01 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "001_initial_v3_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GLOBAL_TABLES = (
    "plans",
    "users",
    "email_tokens",
    "email_outbox",
    "shopee_uid_registry",
    "prewarmed_profiles",
)

TENANT_TABLES = (
    "user_sessions",
    "usage_daily",
    "usage_daily_accounts",
    "api_usage_ledger",
    "desktop_devices",
    "shopee_device_profiles",
    "shopee_accounts",
    "shopee_account_videos",
    "tiktok_channels",
    "tiktok_videos",
    "tiktok_products",
    "tiktok_video_products",
    "shopee_products",
    "product_matches",
    "match_audit",
    "download_jobs",
    "media_assets",
    "mix_presets",
    "render_jobs",
    "publish_campaigns",
    "publish_jobs",
    "publish_job_transitions",
    "user_settings",
    "activity_events",
)


def upgrade() -> None:
    # PostgreSQL 16 natively provides gen_random_uuid() in core, and required
    # extensions (`unaccent`, `pg_trgm`, `pgcrypto`) are pre-created by the
    # superuser init script (`infra/postgres/init_roles.sh` / `setup_local_env.py`)
    # so `svs_migrator` (NOSUPERUSER) can run migrations cleanly without superuser rights.

    # =========================================================================
    # GROUP A: 6 GLOBAL TABLES (NO RLS)
    # =========================================================================

    # 1. plans
    op.execute(
        """
        CREATE TABLE plans (
            code TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            max_shopee_accounts INT NOT NULL CHECK (max_shopee_accounts > 0),
            daily_publish_per_account INT NOT NULL CHECK (daily_publish_per_account > 0),
            daily_api_units_limit INT NOT NULL CHECK (daily_api_units_limit > 0),
            max_tiktok_channels INT NOT NULL CHECK (max_tiktok_channels > 0),
            max_desktop_devices INT NOT NULL CHECK (max_desktop_devices > 0),
            price_vnd_monthly INT NOT NULL DEFAULT 0 CHECK (price_vnd_monthly >= 0),
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 2. users
    op.execute(
        """
        CREATE TABLE users (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            google_sub TEXT UNIQUE,
            name TEXT NOT NULL DEFAULT '',
            avatar_url TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
            email_verified BOOLEAN NOT NULL DEFAULT FALSE,
            email_verified_at TIMESTAMPTZ,
            plan_code TEXT NOT NULL DEFAULT 'free' REFERENCES plans(code),
            plan_expires_at TIMESTAMPTZ,
            failed_login_count INT NOT NULL DEFAULT 0,
            locked_until TIMESTAMPTZ,
            is_suspended BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 3. email_tokens
    op.execute(
        """
        CREATE TABLE email_tokens (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            purpose TEXT NOT NULL CHECK (purpose IN ('verify_email', 'reset_password')),
            token_hash TEXT NOT NULL UNIQUE,
            failed_attempts INT NOT NULL DEFAULT 0,
            expires_at TIMESTAMPTZ NOT NULL,
            consumed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_email_tokens_user_purpose ON email_tokens (user_id, purpose, created_at DESC);
        """
    )

    # 4. email_outbox
    op.execute(
        """
        CREATE TABLE email_outbox (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            to_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            purpose TEXT NOT NULL,
            body_preview TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'FAILED')),
            error TEXT NOT NULL DEFAULT '',
            sent_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_email_outbox_to_created ON email_outbox (to_email, created_at DESC);
        """
    )

    # 5. shopee_uid_registry
    op.execute(
        """
        CREATE TABLE shopee_uid_registry (
            spc_u TEXT PRIMARY KEY,
            owner_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            last_owner_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
            device_profile_name TEXT NOT NULL UNIQUE,
            hw_model TEXT NOT NULL DEFAULT '',
            bound_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            unbound_at TIMESTAMPTZ,
            cooldown_until TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_shopee_uid_registry_owner ON shopee_uid_registry (owner_user_id);
        """
    )

    # 6. prewarmed_profiles
    op.execute(
        """
        CREATE TABLE prewarmed_profiles (
            profile_name TEXT PRIMARY KEY,
            hw_key TEXT NOT NULL,
            hw_model TEXT NOT NULL,
            android_id TEXT NOT NULL,
            b1_len INT NOT NULL CHECK (b1_len = 76),
            status TEXT NOT NULL DEFAULT 'READY' CHECK (status IN ('READY', 'ASSIGNED', 'CORRUPT')),
            assigned_spc_u TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            assigned_at TIMESTAMPTZ
        );
        CREATE INDEX idx_prewarmed_profiles_status ON prewarmed_profiles (status, created_at ASC);
        """
    )

    # =========================================================================
    # GROUP B: 24 TENANT TABLES (ENABLE + FORCE ROW LEVEL SECURITY)
    # =========================================================================

    # 1. user_sessions
    op.execute(
        """
        CREATE TABLE user_sessions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            refresh_token_hash TEXT NOT NULL UNIQUE,
            user_agent TEXT NOT NULL DEFAULT '',
            ip_address TEXT NOT NULL DEFAULT '',
            expires_at TIMESTAMPTZ NOT NULL,
            rotated_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_user_sessions_user ON user_sessions (user_id, created_at DESC);
        """
    )

    # 2. usage_daily
    op.execute(
        """
        CREATE TABLE usage_daily (
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            usage_date DATE NOT NULL,
            tiktok_requests_used INT NOT NULL DEFAULT 0 CHECK (tiktok_requests_used >= 0),
            shopee_requests_used INT NOT NULL DEFAULT 0 CHECK (shopee_requests_used >= 0),
            shopee_signs_used INT NOT NULL DEFAULT 0 CHECK (shopee_signs_used >= 0),
            publish_total_used INT NOT NULL DEFAULT 0 CHECK (publish_total_used >= 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, usage_date)
        );
        """
    )

    # 3. usage_daily_accounts
    op.execute(
        """
        CREATE TABLE usage_daily_accounts (
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            account_id UUID NOT NULL,
            usage_date DATE NOT NULL,
            publish_count INT NOT NULL DEFAULT 0 CHECK (publish_count >= 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, account_id, usage_date)
        );
        """
    )

    # 4. api_usage_ledger
    op.execute(
        """
        CREATE TABLE api_usage_ledger (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            usage_date DATE NOT NULL,
            provider TEXT NOT NULL CHECK (provider IN ('tiktok', 'shopee')),
            action TEXT NOT NULL,
            is_signed BOOLEAN NOT NULL DEFAULT FALSE,
            account_id UUID,
            units INT NOT NULL DEFAULT 1,
            status_code INT,
            latency_ms INT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 5. desktop_devices
    op.execute(
        """
        CREATE TABLE desktop_devices (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            machine_id TEXT NOT NULL,
            hostname TEXT NOT NULL DEFAULT '',
            os_label TEXT NOT NULL DEFAULT '',
            app_version TEXT NOT NULL DEFAULT '',
            token_hash TEXT NOT NULL UNIQUE,
            preview_addr TEXT NOT NULL DEFAULT '',
            is_online BOOLEAN NOT NULL DEFAULT FALSE,
            last_seen_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, machine_id)
        );
        """
    )

    # 6. shopee_device_profiles
    op.execute(
        """
        CREATE TABLE shopee_device_profiles (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            profile_name TEXT NOT NULL,
            spc_u TEXT NOT NULL DEFAULT '',
            hw_model TEXT NOT NULL DEFAULT '',
            android_id TEXT NOT NULL DEFAULT '',
            properties_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            b1_len INT NOT NULL CHECK (b1_len = 76),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, profile_name)
        );
        """
    )

    # 7. shopee_accounts
    op.execute(
        """
        CREATE TABLE shopee_accounts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            spc_u TEXT NOT NULL,
            username TEXT NOT NULL DEFAULT '',
            nickname TEXT NOT NULL DEFAULT '',
            avatar_url TEXT NOT NULL DEFAULT '',
            shop_id TEXT NOT NULL DEFAULT '',
            affiliate_id TEXT NOT NULL DEFAULT '',
            cookie_raw_enc BYTEA,
            cookie_whitelist_enc BYTEA,
            cookie_preview TEXT NOT NULL DEFAULT '',
            cookie_keys_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            has_spc_st BOOLEAN NOT NULL DEFAULT FALSE,
            cookie_status TEXT NOT NULL DEFAULT 'UNKNOWN',
            cookie_error TEXT NOT NULL DEFAULT '',
            egress_mode TEXT NOT NULL DEFAULT 'pc_tunnel' CHECK (egress_mode IN ('pc_tunnel', 'proxy')),
            proxy_url_enc BYTEA,
            proxy_meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            device_profile_name TEXT NOT NULL DEFAULT '',
            device_model TEXT NOT NULL DEFAULT '',
            device_android_id TEXT NOT NULL DEFAULT '',
            permissions_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            finance_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            perf_30d_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            notifications_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            notifications_read_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            daily_quota INT NULL,
            perf_range TEXT NULL,
            no_cart_policy TEXT NOT NULL DEFAULT 'inherit' CHECK (no_cart_policy IN ('inherit', 'block', 'post_without_cart')),
            group_name TEXT NOT NULL DEFAULT '',
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            requires_approval BOOLEAN NOT NULL DEFAULT FALSE,
            min_interval_sec INT NOT NULL DEFAULT 0,
            timeline_next_cursor TEXT NOT NULL DEFAULT '',
            timeline_has_more BOOLEAN NOT NULL DEFAULT FALSE,
            notes TEXT NOT NULL DEFAULT '',
            last_checked_at TIMESTAMPTZ,
            last_synced_at TIMESTAMPTZ,
            archived_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX uq_shopee_accounts_user_name_active
            ON shopee_accounts (user_id, name)
            WHERE archived_at IS NULL;
        CREATE UNIQUE INDEX uq_shopee_accounts_spc_u_active
            ON shopee_accounts (spc_u)
            WHERE archived_at IS NULL AND spc_u <> '';
        """
    )

    # 8. shopee_account_videos
    op.execute(
        """
        CREATE TABLE shopee_account_videos (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            account_id UUID NOT NULL REFERENCES shopee_accounts(id) ON DELETE CASCADE,
            post_id TEXT NOT NULL,
            video_id TEXT NOT NULL DEFAULT '',
            caption TEXT NOT NULL DEFAULT '',
            cover_url TEXT NOT NULL DEFAULT '',
            video_url TEXT NOT NULL DEFAULT '',
            products_count INT NOT NULL DEFAULT 0,
            products_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            stats_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            posted_at TIMESTAMPTZ,
            synced_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, account_id, post_id)
        );
        """
    )

    # 9. tiktok_channels
    op.execute(
        """
        CREATE TABLE tiktok_channels (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            handle TEXT NOT NULL,
            source_url TEXT NOT NULL DEFAULT '',
            display_name TEXT NOT NULL DEFAULT '',
            nickname TEXT NOT NULL DEFAULT '',
            sec_uid TEXT NOT NULL DEFAULT '',
            tiktok_user_id TEXT NOT NULL DEFAULT '',
            avatar_url TEXT NOT NULL DEFAULT '',
            follower_count BIGINT NOT NULL DEFAULT 0,
            heart_count BIGINT NOT NULL DEFAULT 0,
            profile_video_count INT NOT NULL DEFAULT 0,
            max_videos INT NOT NULL DEFAULT 50,
            only_with_products BOOLEAN NULL,
            min_views INT NULL,
            crawl_status TEXT NOT NULL DEFAULT 'IDLE',
            crawl_error TEXT NOT NULL DEFAULT '',
            last_crawl_count INT NOT NULL DEFAULT 0,
            last_new_videos INT NOT NULL DEFAULT 0,
            last_updated_videos INT NOT NULL DEFAULT 0,
            last_crawled_at TIMESTAMPTZ,
            notes TEXT NOT NULL DEFAULT '',
            archived_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX uq_tiktok_channels_user_handle_active
            ON tiktok_channels (user_id, handle)
            WHERE archived_at IS NULL;
        """
    )

    # 10. tiktok_videos
    op.execute(
        """
        CREATE TABLE tiktok_videos (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            channel_id UUID REFERENCES tiktok_channels(id) ON DELETE SET NULL,
            video_id TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            duration_sec INT NOT NULL DEFAULT 0,
            cover_url TEXT NOT NULL DEFAULT '',
            play_url TEXT NOT NULL DEFAULT '',
            play_api_url TEXT NOT NULL DEFAULT '',
            tt_chain_token TEXT NOT NULL DEFAULT '',
            views BIGINT NOT NULL DEFAULT 0,
            likes BIGINT NOT NULL DEFAULT 0,
            comments BIGINT NOT NULL DEFAULT 0,
            shares BIGINT NOT NULL DEFAULT 0,
            has_shop_product BOOLEAN NOT NULL DEFAULT FALSE,
            is_ec_video BOOLEAN NOT NULL DEFAULT FALSE,
            local_status TEXT NOT NULL DEFAULT 'REMOTE' CHECK (local_status IN ('REMOTE', 'DOWNLOADED', 'MIXED')),
            asset_id TEXT NOT NULL DEFAULT '',
            mix_status TEXT NOT NULL DEFAULT 'NOT_DOWNLOADED',
            latest_render_id UUID,
            latest_render_asset_id TEXT NOT NULL DEFAULT '',
            last_preset_name TEXT NOT NULL DEFAULT '',
            created_time TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, video_id)
        );
        """
    )

    # 11. tiktok_products
    op.execute(
        """
        CREATE TABLE tiktok_products (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            product_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            anchor_keyword TEXT NOT NULL DEFAULT '',
            category_path TEXT NOT NULL DEFAULT '',
            cover_url TEXT NOT NULL DEFAULT '',
            images_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            selected_image_index INT NOT NULL DEFAULT 0,
            crop_box_json JSONB,
            auto_match_status TEXT NOT NULL DEFAULT 'PENDING',
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, product_id)
        );
        """
    )

    # 12. tiktok_video_products (Composite FKs)
    op.execute(
        """
        CREATE TABLE tiktok_video_products (
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            video_id TEXT NOT NULL,
            product_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, video_id, product_id),
            CONSTRAINT fk_tvp_video
                FOREIGN KEY (user_id, video_id)
                REFERENCES tiktok_videos(user_id, video_id)
                ON DELETE CASCADE,
            CONSTRAINT fk_tvp_product
                FOREIGN KEY (user_id, product_id)
                REFERENCES tiktok_products(user_id, product_id)
                ON DELETE CASCADE
        );
        """
    )

    # 13. shopee_products
    op.execute(
        """
        CREATE TABLE shopee_products (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            external_id TEXT NOT NULL,
            item_id TEXT NOT NULL DEFAULT '',
            shop_id TEXT NOT NULL DEFAULT '',
            shop_name TEXT NOT NULL DEFAULT '',
            is_mall BOOLEAN NOT NULL DEFAULT FALSE,
            title TEXT NOT NULL DEFAULT '',
            price_vnd BIGINT NOT NULL DEFAULT 0,
            sold_count INT NOT NULL DEFAULT 0,
            rating_star NUMERIC(3, 2) NOT NULL DEFAULT 0,
            comm_rate NUMERIC(6, 4) NOT NULL DEFAULT 0,
            offer_link TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL DEFAULT '',
            images_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, external_id)
        );
        """
    )

    # 14. product_matches
    op.execute(
        """
        CREATE TABLE product_matches (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            tiktok_product_id UUID NOT NULL REFERENCES tiktok_products(id) ON DELETE CASCADE,
            shopee_product_id UUID NOT NULL REFERENCES shopee_products(id) ON DELETE CASCADE,
            confidence NUMERIC(5, 4) NOT NULL DEFAULT 0,
            image_score NUMERIC(5, 4) NOT NULL DEFAULT 0,
            text_score NUMERIC(5, 4) NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'REVIEW' CHECK (status IN ('CONFIRMED', 'REVIEW', 'REJECTED', 'INVALIDATED')),
            source TEXT NOT NULL DEFAULT 'hybrid',
            image_index INT NOT NULL DEFAULT 0,
            crop_box_json JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, tiktok_product_id, shopee_product_id)
        );
        """
    )

    # 15. match_audit
    op.execute(
        """
        CREATE TABLE match_audit (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            tiktok_product_id UUID,
            shopee_product_id UUID,
            action TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT,
            meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 16. download_jobs (Composite FK)
    op.execute(
        """
        CREATE TABLE download_jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            video_id TEXT NOT NULL,
            device_machine_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED', 'DOWNLOADING', 'COMPLETED', 'FAILED', 'CANCELLED')),
            asset_id TEXT NOT NULL DEFAULT '',
            byte_size BIGINT NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT fk_download_jobs_video
                FOREIGN KEY (user_id, video_id)
                REFERENCES tiktok_videos(user_id, video_id)
                ON DELETE CASCADE
        );
        """
    )

    # 17. media_assets (Multi-PC UNIQUE)
    op.execute(
        """
        CREATE TABLE media_assets (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            asset_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('SOURCE', 'RENDER', 'THUMB')),
            device_machine_id TEXT NOT NULL,
            byte_size BIGINT NOT NULL DEFAULT 0,
            md5 TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            duration_ms BIGINT NOT NULL DEFAULT 0,
            width INT NOT NULL DEFAULT 0,
            height INT NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, device_machine_id, asset_id)
        );
        """
    )

    # 18. mix_presets
    op.execute(
        """
        CREATE TABLE mix_presets (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            params_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, name)
        );
        """
    )

    # 19. render_jobs (Composite FK)
    op.execute(
        """
        CREATE TABLE render_jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            video_id TEXT NOT NULL,
            preset_id UUID REFERENCES mix_presets(id) ON DELETE SET NULL,
            device_machine_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')),
            output_asset_id TEXT NOT NULL DEFAULT '',
            byte_size BIGINT NOT NULL DEFAULT 0,
            duration_ms BIGINT NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT fk_render_jobs_video
                FOREIGN KEY (user_id, video_id)
                REFERENCES tiktok_videos(user_id, video_id)
                ON DELETE CASCADE
        );
        """
    )

    # 20. publish_campaigns
    op.execute(
        """
        CREATE TABLE publish_campaigns (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            account_id UUID NOT NULL REFERENCES shopee_accounts(id) ON DELETE CASCADE,
            channel_handles_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            daily_quota INT NOT NULL DEFAULT 5,
            start_time_hhmm TEXT NOT NULL DEFAULT '08:00',
            end_time_hhmm TEXT NOT NULL DEFAULT '22:00',
            jitter_minutes INT NOT NULL DEFAULT 15,
            caption_template TEXT NOT NULL DEFAULT '{product_title} {hashtags}',
            auto_attach_product BOOLEAN NOT NULL DEFAULT TRUE,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 21. publish_jobs (Composite FK + QUEUED & DRYRUN_OK + Partial Unique Indexes)
    op.execute(
        """
        CREATE TABLE publish_jobs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL DEFAULT '',
            account_id UUID NOT NULL REFERENCES shopee_accounts(id) ON DELETE CASCADE,
            campaign_id UUID REFERENCES publish_campaigns(id) ON DELETE SET NULL,
            tiktok_video_id TEXT,
            local_asset_id TEXT NOT NULL DEFAULT '',
            caption TEXT NOT NULL DEFAULT '',
            shopee_products_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (
                status IN (
                    'QUEUED',
                    'SCHEDULED',
                    'PREPARING_MIX',
                    'READY',
                    'RUNNING',
                    'RETRY_WAIT',
                    'PUBLISHED',
                    'DRYRUN_OK',
                    'FAILED',
                    'OUTCOME_UNKNOWN',
                    'CANCELLED'
                )
            ),
            checkpoint TEXT NOT NULL DEFAULT '',
            attempt_count INT NOT NULL DEFAULT 0,
            next_retry_at TIMESTAMPTZ,
            lease_token UUID,
            lease_expires_at TIMESTAMPTZ,
            target_date DATE NOT NULL,
            scheduled_at TIMESTAMPTZ,
            executed_at TIMESTAMPTZ,
            published_post_id TEXT NOT NULL DEFAULT '',
            published_post_url TEXT NOT NULL DEFAULT '',
            response_code INT,
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT fk_publish_jobs_video
                FOREIGN KEY (user_id, tiktok_video_id)
                REFERENCES tiktok_videos(user_id, video_id)
                ON DELETE SET NULL (tiktok_video_id)
        );
        CREATE UNIQUE INDEX uq_publish_jobs_user_idempotency
            ON publish_jobs (user_id, idempotency_key)
            WHERE idempotency_key <> '';
        CREATE UNIQUE INDEX uq_publish_jobs_running_per_account
            ON publish_jobs (user_id, account_id)
            WHERE status = 'RUNNING';
        """
    )

    # 22. publish_job_transitions
    op.execute(
        """
        CREATE TABLE publish_job_transitions (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            job_id UUID NOT NULL REFERENCES publish_jobs(id) ON DELETE CASCADE,
            from_status TEXT NOT NULL DEFAULT '',
            to_status TEXT NOT NULL,
            checkpoint TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # 23. user_settings
    op.execute(
        """
        CREATE TABLE user_settings (
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            key TEXT NOT NULL,
            value_json JSONB NOT NULL,
            revision INT NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, key)
        );
        """
    )

    # 24. activity_events
    op.execute(
        """
        CREATE TABLE activity_events (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            level TEXT NOT NULL DEFAULT 'INFO',
            area TEXT NOT NULL DEFAULT '',
            action_status TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            account_name TEXT NOT NULL DEFAULT '',
            video_id TEXT NOT NULL DEFAULT '',
            job_id UUID,
            response_code INT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )

    # =========================================================================
    # PERFORMANCE INDEXES (docs/04 Section 6)
    # =========================================================================
    op.execute(
        """
        CREATE INDEX idx_publish_jobs_runnable
            ON publish_jobs (status, scheduled_at, next_retry_at)
            WHERE status IN ('SCHEDULED', 'READY', 'RETRY_WAIT');

        CREATE INDEX idx_publish_jobs_account_target_date
            ON publish_jobs (user_id, account_id, target_date)
            WHERE status IN ('SCHEDULED', 'PREPARING_MIX', 'READY', 'RUNNING', 'RETRY_WAIT', 'PUBLISHED');

        CREATE INDEX idx_tiktok_videos_user_filter
            ON tiktok_videos (user_id, channel_id, local_status, created_time DESC);

        CREATE INDEX idx_api_usage_ledger_user_date
            ON api_usage_ledger (user_id, usage_date, provider);

        CREATE INDEX idx_activity_events_user_created
            ON activity_events (user_id, created_at DESC);
        """
    )

    # =========================================================================
    # ENABLE + FORCE ROW LEVEL SECURITY ON ALL 24 TENANT TABLES
    # =========================================================================
    for tbl in TENANT_TABLES:
        op.execute(
            f"""
            ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON {tbl}
                FOR ALL
                TO PUBLIC
                USING (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
                WITH CHECK (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid);
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_migrator') THEN
                    CREATE POLICY migrator_sec_definer_bypass ON {tbl}
                        FOR ALL
                        TO svs_migrator
                        USING (true)
                        WITH CHECK (true);
                END IF;
            END $$;
            """
        )

    # =========================================================================
    # IMMUTABLE VIETNAMESE UNACCENT FUNCTION (docs/04 Section 6)
    # =========================================================================
    op.execute(
        """
        CREATE OR REPLACE FUNCTION unaccent_vi(p_text TEXT)
        RETURNS TEXT
        LANGUAGE sql
        IMMUTABLE
        STRICT
        SET search_path = public
        AS $$
            SELECT lower(
                translate(
                    p_text,
                    'àáảãạăằắẳẵặâầấẩẫậÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬèéẻẽẹêềếểễệÈÉẺẼẸÊỀẾỂỄỆìíỉĩịÌÍỈĨỊòóỏõọôồốổỗộơờớởỡợÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢùúủũụưừứửữựÙÚỦŨỤƯỪỨỬỮỰỳýỷỹỵỲÝỶỸỴđĐ',
                    'aaaaaaaaaaaaaaaaaAAAAAAAAAAAAAAAAAeeeeeeeeeeeEEEEEEEEEEEiiiiiIIIIIoooooooooooooooooOOOOOOOOOOOOOOOOOuuuuuuuuuuuUUUUUUUUUUUyyyyyYYYYYdD'
                )
            );
        $$;
        """
    )

    # =========================================================================
    # 10 SECURITY DEFINER FUNCTIONS (7 CORE + 3 ADMIN)
    # =========================================================================

    # 1. lookup_user_session_by_hash
    op.execute(
        """
        CREATE OR REPLACE FUNCTION lookup_user_session_by_hash(p_token_hash TEXT)
        RETURNS TABLE(session_id UUID, user_id UUID)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT s.id AS session_id, s.user_id
            FROM user_sessions s
            WHERE s.refresh_token_hash = p_token_hash
            LIMIT 1;
        $$;
        """
    )

    # 2. authenticate_desktop_device
    op.execute(
        """
        CREATE OR REPLACE FUNCTION authenticate_desktop_device(p_token_hash TEXT)
        RETURNS TABLE(user_id UUID, machine_id TEXT, hostname TEXT)
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = public
        AS $$
            SELECT d.user_id, d.machine_id, d.hostname
            FROM desktop_devices d
            JOIN users u ON u.id = d.user_id
            WHERE d.token_hash = p_token_hash
              AND u.is_suspended = FALSE
            LIMIT 1;
        $$;
        """
    )

    # 3. get_runnable_publish_jobs
    op.execute(
        """
        CREATE OR REPLACE FUNCTION get_runnable_publish_jobs(max_rows INT DEFAULT 10)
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
        """
    )

    # 4. recover_stale_running_publish_jobs
    op.execute(
        """
        CREATE OR REPLACE FUNCTION recover_stale_running_publish_jobs(stale_minutes INT DEFAULT 15)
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
            -- Safe auto-retry only when checkpoint = 'CLAIMED' and attempt_count < 3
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

            -- Exhausted retries before external side effects -> FAILED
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

            -- Any external side-effect checkpoint (UPLOAD_RECEIPTED, PUBLISH_SENT, etc.) -> OUTCOME_UNKNOWN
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

    # 5. recover_stale_background_jobs
    op.execute(
        """
        CREATE OR REPLACE FUNCTION recover_stale_background_jobs(stale_minutes INT DEFAULT 30)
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

            RETURN QUERY SELECT v_render, v_mix;
        END;
        $$;
        """
    )

    # 6. cleanup_expired_records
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
            v_tokens INT := 0;
            v_events INT := 0;
            v_ledger INT := 0;
        BEGIN
            DELETE FROM user_sessions
            WHERE expires_at < NOW() - INTERVAL '1 day'
               OR (revoked_at IS NOT NULL AND revoked_at < NOW() - INTERVAL '7 days');
            GET DIAGNOSTICS v_sessions = ROW_COUNT;

            DELETE FROM email_tokens
            WHERE expires_at < NOW() - INTERVAL '1 day';
            GET DIAGNOSTICS v_tokens = ROW_COUNT;

            DELETE FROM activity_events
            WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_events = ROW_COUNT;

            DELETE FROM api_usage_ledger
            WHERE created_at < NOW() - INTERVAL '90 days';
            GET DIAGNOSTICS v_ledger = ROW_COUNT;

            RETURN jsonb_build_object(
                'user_sessions', v_sessions,
                'email_tokens', v_tokens,
                'activity_events', v_events,
                'api_usage_ledger', v_ledger
            );
        END;
        $$;
        """
    )

    # 7. reset_all_desktop_devices_offline
    op.execute(
        """
        CREATE OR REPLACE FUNCTION reset_all_desktop_devices_offline()
        RETURNS INT
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public
        AS $$
        DECLARE
            v_count INT := 0;
        BEGIN
            UPDATE desktop_devices
            SET is_online = FALSE
            WHERE is_online = TRUE;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count;
        END;
        $$;
        """
    )

    # 8. admin_list_users_overview
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_list_users_overview(
            p_admin_user_id UUID,
            p_usage_date DATE,
            p_search TEXT DEFAULT '',
            p_limit INT DEFAULT 50,
            p_offset INT DEFAULT 0
        )
        RETURNS TABLE(
            id UUID,
            email TEXT,
            name TEXT,
            role TEXT,
            email_verified BOOLEAN,
            plan_code TEXT,
            plan_display_name TEXT,
            plan_expires_at TIMESTAMPTZ,
            is_suspended BOOLEAN,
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
                FROM users u_chk
                WHERE u_chk.id = p_admin_user_id
                  AND u_chk.role = 'admin'
                  AND u_chk.is_suspended = FALSE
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
                u.role,
                u.email_verified,
                u.plan_code,
                pl.display_name AS plan_display_name,
                u.plan_expires_at,
                u.is_suspended,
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

    # 9. admin_get_usage_summary
    op.execute(
        """
        CREATE OR REPLACE FUNCTION admin_get_usage_summary(
            p_admin_user_id UUID,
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
                FROM users u_chk
                WHERE u_chk.id = p_admin_user_id
                  AND u_chk.role = 'admin'
                  AND u_chk.is_suspended = FALSE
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

    # 10. admin_update_plan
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

    # =========================================================================
    # SEED 4 PLANS (free, vip1, vip2, vip3)
    # =========================================================================
    op.execute(
        """
        INSERT INTO plans (
            code,
            display_name,
            max_shopee_accounts,
            daily_publish_per_account,
            daily_api_units_limit,
            max_tiktok_channels,
            max_desktop_devices,
            price_vnd_monthly
        )
        VALUES
            ('free', 'Dùng thử', 1,  2,   30,   3, 1, 0),
            ('vip1', 'VIP 1',    2,  5,  200,  10, 2, 0),
            ('vip2', 'VIP 2',    3, 50, 1000,  30, 3, 0),
            ('vip3', 'VIP 3',   10, 50, 5000, 100, 5, 0)
        ON CONFLICT (code) DO NOTHING;
        """
    )

    # =========================================================================
    # STRICT GRANT / REVOKE MATRIX FOR svs_app (NOSUPERUSER NOBYPASSRLS)
    # =========================================================================
    tenant_list_sql = ", ".join(TENANT_TABLES)
    op.execute(
        f"""
        REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svs_app') THEN
                GRANT USAGE ON SCHEMA public TO svs_app;

                -- plans & alembic_version: SELECT ONLY
                REVOKE ALL ON TABLE plans FROM svs_app;
                GRANT SELECT ON TABLE plans TO svs_app;

                IF to_regclass('public.alembic_version') IS NOT NULL THEN
                    REVOKE ALL ON TABLE alembic_version FROM svs_app;
                    GRANT SELECT ON TABLE alembic_version TO svs_app;
                END IF;

                -- Global tables: SELECT, INSERT, UPDATE (plus DELETE on email_tokens)
                REVOKE ALL ON TABLE users, email_outbox, shopee_uid_registry, prewarmed_profiles FROM svs_app;
                GRANT SELECT, INSERT, UPDATE ON TABLE users, email_outbox, shopee_uid_registry, prewarmed_profiles TO svs_app;

                REVOKE ALL ON TABLE email_tokens FROM svs_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE email_tokens TO svs_app;

                -- 24 Tenant tables: SELECT, INSERT, UPDATE, DELETE (guarded by FORCE RLS)
                REVOKE ALL ON TABLE {tenant_list_sql} FROM svs_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tenant_list_sql} TO svs_app;

                -- Sequences
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO svs_app;

                -- Explicit EXECUTE grants for unaccent_vi + 10 SECURITY DEFINER functions
                GRANT EXECUTE ON FUNCTION unaccent_vi(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION lookup_user_session_by_hash(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION authenticate_desktop_device(TEXT) TO svs_app;
                GRANT EXECUTE ON FUNCTION get_runnable_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_running_publish_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION recover_stale_background_jobs(INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION cleanup_expired_records() TO svs_app;
                GRANT EXECUTE ON FUNCTION reset_all_desktop_devices_offline() TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_list_users_overview(UUID, DATE, TEXT, INT, INT) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_get_usage_summary(UUID, DATE, DATE, UUID) TO svs_app;
                GRANT EXECUTE ON FUNCTION admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN) TO svs_app;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP FUNCTION IF EXISTS admin_update_plan(UUID, TEXT, TEXT, INT, INT, INT, INT, INT, INT, BOOLEAN);
        DROP FUNCTION IF EXISTS admin_get_usage_summary(UUID, DATE, DATE, UUID);
        DROP FUNCTION IF EXISTS admin_list_users_overview(UUID, DATE, TEXT, INT, INT);
        DROP FUNCTION IF EXISTS reset_all_desktop_devices_offline();
        DROP FUNCTION IF EXISTS cleanup_expired_records();
        DROP FUNCTION IF EXISTS recover_stale_background_jobs(INT);
        DROP FUNCTION IF EXISTS recover_stale_running_publish_jobs(INT);
        DROP FUNCTION IF EXISTS get_runnable_publish_jobs(INT);
        DROP FUNCTION IF EXISTS authenticate_desktop_device(TEXT);
        DROP FUNCTION IF EXISTS lookup_user_session_by_hash(TEXT);
        DROP FUNCTION IF EXISTS unaccent_vi(TEXT);
        """
    )

    for tbl in reversed(TENANT_TABLES):
        op.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE;")

    for tbl in reversed(GLOBAL_TABLES):
        op.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE;")
