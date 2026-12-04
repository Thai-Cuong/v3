"""Export all 33 SQLAlchemy 2.0 ORM models."""

from app.models.admin import AdminAuditLog, AdminSession, AdminUser
from app.models.auth import EmailOutbox, EmailToken, Plan, User, UserSession
from app.models.base import Base
from app.models.desktop import DesktopDevice
from app.models.matching import MatchAudit, ProductMatch, ShopeeProduct
from app.models.publishing import (
    ActivityEvent,
    PublishCampaign,
    PublishJob,
    PublishJobTransition,
    UserSetting,
)
from app.models.quota import ApiUsageLedger, UsageDaily, UsageDailyAccount
from app.models.shopee import (
    PrewarmedProfile,
    ShopeeAccount,
    ShopeeAccountVideo,
    ShopeeDeviceProfile,
    ShopeeUidRegistry,
)
from app.models.studio import MediaAsset, MixPreset, RenderJob
from app.models.tiktok import (
    DownloadJob,
    TiktokChannel,
    TiktokProduct,
    TiktokVideo,
    TiktokVideoProduct,
)

__all__ = [
    "Base",
    "AdminUser",
    "AdminSession",
    "AdminAuditLog",
    "Plan",
    "User",
    "UserSession",
    "EmailToken",
    "EmailOutbox",
    "UsageDaily",
    "UsageDailyAccount",
    "ApiUsageLedger",
    "DesktopDevice",
    "ShopeeUidRegistry",
    "PrewarmedProfile",
    "ShopeeDeviceProfile",
    "ShopeeAccount",
    "ShopeeAccountVideo",
    "TiktokChannel",
    "TiktokVideo",
    "TiktokProduct",
    "TiktokVideoProduct",
    "DownloadJob",
    "ShopeeProduct",
    "ProductMatch",
    "MatchAudit",
    "MixPreset",
    "MediaAsset",
    "RenderJob",
    "PublishCampaign",
    "PublishJob",
    "PublishJobTransition",
    "UserSetting",
    "ActivityEvent",
]
