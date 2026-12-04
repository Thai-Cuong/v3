"""Vietnamese `unaccent_vi()` global command search service."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import with_tenant_tx
from app.models.auth import User
from app.schemas.system import (
    CommandSearchAccount,
    CommandSearchChannel,
    CommandSearchMatchingRow,
    CommandSearchPublishJob,
    CommandSearchResponse,
    CommandSearchVideo,
)


def escape_like(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def run_command_search(
    q: str,
    current_user: User,
    session: AsyncSession,
) -> CommandSearchResponse:
    """Global Vietnamese accent-insensitive search powered by PostgreSQL `unaccent_vi()` under FORCE RLS."""
    cleaned = q.strip()
    if not cleaned:
        return CommandSearchResponse(
            query="",
            accounts=[],
            channels=[],
            videos=[],
            publish_jobs=[],
            matching_rows=[],
        )

    pattern = f"%{escape_like(cleaned)}%"

    async with with_tenant_tx(session, current_user.id):
        account_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name, username, cookie_status, spc_u
                    FROM shopee_accounts
                    WHERE user_id = :uid
                      AND archived_at IS NULL
                      AND (
                          unaccent_vi(name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(username) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(nickname) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR spc_u ILIKE :pat ESCAPE '\\'
                      )
                    ORDER BY updated_at DESC, created_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        channel_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        c.id, c.handle,
                        COALESCE(NULLIF(c.display_name, ''), c.nickname, '') AS display_name,
                        (SELECT COUNT(*) FROM tiktok_videos v WHERE v.user_id = c.user_id AND v.channel_id = c.id) AS video_count
                    FROM tiktok_channels c
                    WHERE c.user_id = :uid
                      AND c.archived_at IS NULL
                      AND (
                          unaccent_vi(c.handle) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(c.display_name) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(c.nickname) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY c.created_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        video_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        v.video_id, v.description AS caption,
                        COALESCE(c.handle, '') AS handle,
                        v.local_status, v.mix_status
                    FROM tiktok_videos v
                    LEFT JOIN tiktok_channels c ON c.id = v.channel_id AND c.user_id = v.user_id
                    WHERE v.user_id = :uid
                      AND (
                          v.video_id ILIKE :pat ESCAPE '\\'
                          OR unaccent_vi(v.description) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(COALESCE(c.handle, '')) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY v.updated_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        job_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        j.id,
                        COALESCE(j.tiktok_video_id, '') AS video_id,
                        j.published_post_id AS post_id,
                        j.caption,
                        j.status,
                        COALESCE(a.name, '') AS account_name,
                        j.target_date,
                        j.scheduled_at
                    FROM publish_jobs j
                    LEFT JOIN shopee_accounts a ON a.id = j.account_id AND a.user_id = j.user_id
                    WHERE j.user_id = :uid
                      AND (
                          unaccent_vi(j.caption) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(COALESCE(a.name, '')) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR COALESCE(j.tiktok_video_id, '') ILIKE :pat ESCAPE '\\'
                          OR j.published_post_id ILIKE :pat ESCAPE '\\'
                      )
                    ORDER BY COALESCE(j.scheduled_at, j.created_at) DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

        matching_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        tp.product_id,
                        tp.title,
                        CASE
                            WHEN EXISTS (
                                SELECT 1 FROM product_matches pm
                                WHERE pm.user_id = tp.user_id AND pm.tiktok_product_id = tp.id AND pm.status = 'CONFIRMED'
                            ) THEN 'CONFIRMED'
                            WHEN EXISTS (
                                SELECT 1 FROM product_matches pm
                                WHERE pm.user_id = tp.user_id AND pm.tiktok_product_id = tp.id AND pm.status = 'REVIEW'
                            ) THEN 'REVIEW'
                            WHEN tp.auto_match_status = 'REJECTED' THEN 'REJECTED'
                            ELSE 'UNMATCHED'
                        END AS row_status,
                        (
                            SELECT COUNT(DISTINCT tvp.video_id)
                            FROM tiktok_video_products tvp
                            WHERE tvp.user_id = tp.user_id AND tvp.product_id = tp.product_id
                        ) AS video_count
                    FROM tiktok_products tp
                    WHERE tp.user_id = :uid
                      AND (
                          tp.product_id ILIKE :pat ESCAPE '\\'
                          OR unaccent_vi(tp.title) LIKE unaccent_vi(:pat) ESCAPE '\\'
                          OR unaccent_vi(tp.anchor_keyword) LIKE unaccent_vi(:pat) ESCAPE '\\'
                      )
                    ORDER BY tp.updated_at DESC
                    LIMIT 8
                    """
                ),
                {"uid": current_user.id, "pat": pattern},
            )
        ).mappings().all()

    return CommandSearchResponse(
        query=cleaned,
        accounts=[
            CommandSearchAccount(
                id=r["id"],
                name=str(r["name"]),
                username=str(r["username"] or ""),
                cookie_status=str(r["cookie_status"] or "UNKNOWN"),
                spc_u=str(r["spc_u"] or ""),
            )
            for r in account_rows
        ],
        channels=[
            CommandSearchChannel(
                id=r["id"],
                handle=str(r["handle"]),
                display_name=str(r["display_name"] or ""),
                video_count=int(r["video_count"]),
            )
            for r in channel_rows
        ],
        videos=[
            CommandSearchVideo(
                video_id=str(r["video_id"]),
                caption=str(r["caption"] or ""),
                handle=str(r["handle"] or ""),
                local_status=str(r["local_status"] or "REMOTE"),
                mix_status=str(r["mix_status"] or "NOT_DOWNLOADED"),
            )
            for r in video_rows
        ],
        publish_jobs=[
            CommandSearchPublishJob(
                id=r["id"],
                video_id=str(r["video_id"] or ""),
                post_id=str(r["post_id"] or ""),
                caption=str(r["caption"] or ""),
                status=str(r["status"] or "QUEUED"),
                account_name=str(r["account_name"] or ""),
                target_date=r["target_date"],
                scheduled_at=r["scheduled_at"],
            )
            for r in job_rows
        ],
        matching_rows=[
            CommandSearchMatchingRow(
                product_id=str(r["product_id"]),
                title=str(r["title"] or ""),
                row_status=str(r["row_status"] or "UNMATCHED"),
                video_count=int(r["video_count"]),
            )
            for r in matching_rows
        ],
    )
