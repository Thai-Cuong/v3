"""Standardized error envelope `{error: {code, message, details, request_id}}` per docs/06 Section 1.5."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.logging import bind_log_context


class ErrorCode:
    UNAUTHORIZED = "UNAUTHORIZED"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    TOKEN_REVOKED = "TOKEN_REVOKED"
    FORBIDDEN = "FORBIDDEN"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
    EMAIL_NOT_VERIFIED = "EMAIL_NOT_VERIFIED"
    ACCOUNT_SUSPENDED = "ACCOUNT_SUSPENDED"
    ADMIN_REQUIRED = "ADMIN_REQUIRED"
    PLAN_EXPIRED = "PLAN_EXPIRED"
    SHOPEE_UID_ALREADY_BOUND = "SHOPEE_UID_ALREADY_BOUND"
    SHOPEE_UID_DUPLICATE_IN_WORKSPACE = "SHOPEE_UID_DUPLICATE_IN_WORKSPACE"
    SHOPEE_UID_MISMATCH = "SHOPEE_UID_MISMATCH"
    SHOPEE_UID_COOLDOWN = "SHOPEE_UID_COOLDOWN"
    ASSET_NOT_DOWNLOADED = "ASSET_NOT_DOWNLOADED"
    API_QUOTA_EXCEEDED = "API_QUOTA_EXCEEDED"
    PUBLISH_QUOTA_EXCEEDED = "PUBLISH_QUOTA_EXCEEDED"
    ACCOUNT_LIMIT_REACHED = "ACCOUNT_LIMIT_REACHED"
    CHANNEL_LIMIT_REACHED = "CHANNEL_LIMIT_REACHED"
    CHANNEL_DAILY_CREATE_LIMIT = "CHANNEL_DAILY_CREATE_LIMIT"
    CRAWL_COOLDOWN = "CRAWL_COOLDOWN"
    CRAWL_HOURLY_LIMIT = "CRAWL_HOURLY_LIMIT"
    DEVICE_LIMIT_REACHED = "DEVICE_LIMIT_REACHED"
    DESKTOP_OFFLINE = "DESKTOP_OFFLINE"
    REQUEST_TIMESTAMP_EXPIRED = "REQUEST_TIMESTAMP_EXPIRED"
    REPLAY_DETECTED = "REPLAY_DETECTED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    INVALID_TOKEN = "INVALID_TOKEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    BAD_REQUEST = "BAD_REQUEST"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class AppError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        clear_cookies: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.clear_cookies: list[tuple[str, str]] = list(clear_cookies or [])


def get_request_id(request: Request) -> str:
    req_id = getattr(request.state, "request_id", None)
    if isinstance(req_id, str) and req_id:
        return req_id
    new_id = f"req_{uuid.uuid4().hex[:16]}"
    request.state.request_id = new_id
    return new_id


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        }
    }


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("X-Request-Id", "").strip()
        request_id = incoming[:64] if incoming else f"req_{uuid.uuid4().hex[:16]}"
        request.state.request_id = request_id
        with bind_log_context(correlation_id=request_id):
            response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        resp = JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=exc.code,
                message=exc.message,
                details=exc.details,
                request_id=get_request_id(request),
            ),
        )
        if exc.clear_cookies:
            from app.core.config import get_settings

            cfg = get_settings()
            for cookie_name, cookie_path in exc.clear_cookies:
                resp.delete_cookie(
                    key=cookie_name,
                    path=cookie_path,
                    httponly=True,
                    secure=not cfg.is_local,
                    samesite="lax",
                )
        return resp

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                code=ErrorCode.VALIDATION_ERROR,
                message="Dữ liệu đầu vào không hợp lệ.",
                details={"errors": sanitized_errors},
                request_id=get_request_id(request),
            ),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        status_to_code = {
            400: ErrorCode.BAD_REQUEST,
            401: ErrorCode.UNAUTHORIZED,
            403: ErrorCode.FORBIDDEN,
            404: ErrorCode.NOT_FOUND,
            409: ErrorCode.CONFLICT,
            422: ErrorCode.VALIDATION_ERROR,
            429: ErrorCode.RATE_LIMIT_EXCEEDED,
        }
        code = status_to_code.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        msg = exc.detail if isinstance(exc.detail, str) else "Yêu cầu không thành công."
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                code=code,
                message=msg,
                details={},
                request_id=get_request_id(request),
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        req_id = get_request_id(request)
        logging.getLogger(__name__).exception(
            "Unhandled 500 exception on %s %s (request_id=%s): %s",
            request.method,
            request.url.path,
            req_id,
            exc,
        )
        return JSONResponse(
            status_code=500,
            content=build_error_payload(
                code=ErrorCode.INTERNAL_ERROR,
                message="Đã xảy ra lỗi hệ thống nội bộ.",
                details={},
                request_id=req_id,
            ),
        )
