"""Pydantic v2 schemas for Shopee Product Matching (/api/v3/matching/*) with strict 64-bit string IDs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SearchMode = Literal["hybrid", "image", "text"]
MatchStatus = Literal["CONFIRMED", "REVIEW", "REJECTED", "INVALIDATED"]


class CropBoxSchema(BaseModel):
    x: float = Field(default=0.0, ge=0.0)
    y: float = Field(default=0.0, ge=0.0)
    w: float = Field(default=1.0, gt=0.0)
    h: float = Field(default=1.0, gt=0.0)


class MatchedShopeeItem(BaseModel):
    match_id: str | None = None
    shopee_product_id: str | None = None
    item_id: str
    shop_id: str
    external_id: str
    title: str = ""
    shop_name: str = ""
    is_mall: bool = False
    price_vnd: int = 0
    sold_count: int = 0
    rating_star: float = 0.0
    comm_rate: float = 0.0
    offer_link: str = ""
    image_url: str = ""
    images: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    image_score: float = 0.0
    text_score: float = 0.0
    status: str = "REVIEW"
    source: str = "hybrid"


class MatchingTableRow(BaseModel):
    id: str
    product_id: str
    title: str = ""
    anchor_keyword: str = ""
    category_path: str = ""
    cover_url: str = ""
    images: list[str] = Field(default_factory=list)
    selected_image_index: int = 0
    crop_box: dict[str, Any] | None = None
    auto_match_status: str = "PENDING"
    video_count: int = 0
    confirmed_count: int = 0
    matches: list[MatchedShopeeItem] = Field(default_factory=list)
    updated_at: datetime


class MatchingTableResponse(BaseModel):
    items: list[MatchingTableRow] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 0


class MatchingSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tiktok_product_id: str | None = Field(default=None, max_length=64)
    product_id: str | None = Field(default=None, max_length=64)
    video_id: str | None = Field(default=None, max_length=64)
    mode: SearchMode = "hybrid"
    keyword: str = Field(default="", max_length=300)
    image_index: int = Field(default=0, ge=0, le=50)
    crop_box: CropBoxSchema | None = None
    account_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=30, ge=1, le=50)
    target_machine_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def require_owned_workflow_target(self) -> MatchingSearchRequest:
        if not (
            (self.tiktok_product_id or "").strip()
            or (self.product_id or "").strip()
            or (self.video_id or "").strip()
        ):
            raise ValueError("Bắt buộc phải cung cấp tiktok_product_id (hoặc product_id) hoặc video_id thuộc kho của bạn.")
        return self


class MatchingSearchResponse(BaseModel):
    product_id: str | None = None
    mode: SearchMode = "hybrid"
    cached: bool = False
    requests_made: int = 0
    cropped_width: int | None = None
    cropped_height: int | None = None
    candidates: list[MatchedShopeeItem] = Field(default_factory=list)


class BulkAutoMatchRequest(BaseModel):
    product_ids: list[str] = Field(default_factory=list, max_length=100)
    mode: SearchMode = "hybrid"
    account_id: str | None = Field(default=None, max_length=64)
    high_confidence_pct: int | None = Field(default=None, ge=1, le=100)
    target_machine_id: str | None = Field(default=None, max_length=128)


class BulkAutoMatchStatusResponse(BaseModel):
    running: bool = False
    total: int = 0
    processed: int = 0
    auto_confirmed: int = 0
    review_needed: int = 0
    errors: int = 0
    updated_at: str = ""


class RefreshCommissionsItem(BaseModel):
    item_id: str = Field(..., min_length=1, max_length=64)
    shop_id: str = Field(..., min_length=1, max_length=64)


class RefreshCommissionsRequest(BaseModel):
    items: list[RefreshCommissionsItem] = Field(..., min_length=1, max_length=200)
    account_id: str | None = Field(default=None, max_length=64)
    target_machine_id: str | None = Field(default=None, max_length=128)


class RefreshedCommissionEntry(BaseModel):
    item_id: str
    shop_id: str
    comm_rate: float = 0.0
    price_vnd: int = 0
    title: str = ""


class RefreshCommissionsResponse(BaseModel):
    updated_count: int = 0
    items: list[RefreshedCommissionEntry] = Field(default_factory=list)


class ConfirmMatchRequest(BaseModel):
    match_id: str = Field(..., min_length=1, max_length=64)


class BulkConfirmMatchesRequest(BaseModel):
    match_ids: list[str] = Field(..., min_length=1, max_length=100)


class RejectMatchesRequest(BaseModel):
    match_ids: list[str] = Field(default_factory=list, max_length=100)
    tiktok_product_id: str | None = Field(default=None, max_length=64)
    restore: bool = False

    @model_validator(mode="after")
    def _require_target(self) -> RejectMatchesRequest:
        if not self.match_ids and not (self.tiktok_product_id or "").strip():
            raise ValueError("Cần cung cấp match_ids hoặc tiktok_product_id.")
        return self


class MatchActionResponse(BaseModel):
    updated: int = 0
    confirmed_count: int | None = None
    match_ids: list[str] = Field(default_factory=list)


class SaveMatchShopeeItem(BaseModel):
    item_id: str = Field(..., min_length=1, max_length=64)
    shop_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(default="", max_length=500)
    shop_name: str = Field(default="", max_length=255)
    is_mall: bool = False
    price_vnd: int = Field(default=0, ge=0)
    sold_count: int = Field(default=0, ge=0)
    rating_star: float = Field(default=0.0, ge=0.0, le=5.0)
    comm_rate: float = Field(default=0.0, ge=0.0, le=99.9999)
    offer_link: str = Field(default="", max_length=1024)
    image_url: str = Field(default="", max_length=1024)
    images: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class SaveProductMatchesRequest(BaseModel):
    items: list[SaveMatchShopeeItem] = Field(default_factory=list)
    selected_image_index: int | None = Field(default=None, ge=0, le=50)
    crop_box: CropBoxSchema | None = None


class SaveProductMatchesResponse(BaseModel):
    product_id: str
    confirmed_count: int = 0
    matches: list[MatchedShopeeItem] = Field(default_factory=list)


class RefreshProductMediaRequest(BaseModel):
    target_machine_id: str | None = Field(default=None, max_length=128)


class RefreshProductMediaResponse(BaseModel):
    product_id: str
    cover_url: str = ""
    images: list[str] = Field(default_factory=list)
    refreshed_from_video_id: str = ""


class DetectedBoundingBox(BaseModel):
    index: int = 0
    left: float = Field(ge=0.0, le=1.0)
    top: float = Field(ge=0.0, le=1.0)
    width: float = Field(gt=0.0, le=1.0)
    height: float = Field(gt=0.0, le=1.0)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(gt=0)
    h: int = Field(gt=0)
    score: float = Field(default=0.0, ge=0.0)
    label: str = ""


class DetectImageBoxesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tiktok_product_id: str | None = Field(default=None, max_length=64)
    image_index: int = Field(default=0, ge=0, le=50)
    video_id: str | None = Field(default=None, max_length=64)
    account_id: str | None = Field(default=None, max_length=64)
    target_machine_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def require_owned_workflow_target(self) -> DetectImageBoxesRequest:
        if not ((self.tiktok_product_id or "").strip() or (self.video_id or "").strip()):
            raise ValueError("Bắt buộc phải cung cấp tiktok_product_id hoặc video_id thuộc kho của bạn.")
        return self


class DetectImageBoxesResponse(BaseModel):
    image_url: str
    img_w: int
    img_h: int
    cached: bool = False
    boxes: list[DetectedBoundingBox] = Field(default_factory=list)


class ShopeeItemImagesResponse(BaseModel):
    shop_id: str
    item_id: str
    images: list[str] = Field(default_factory=list)
    source: Literal["db", "cache", "pdp"] = "pdp"
