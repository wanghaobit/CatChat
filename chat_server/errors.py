"""Unified API error types and helpers."""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """An error that maps directly onto the public error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            }
        }


def unauthorized(message: str = "未登录或登录已过期") -> ApiError:
    return ApiError("UNAUTHORIZED", message, 401)


def forbidden(message: str = "无权执行此操作") -> ApiError:
    return ApiError("FORBIDDEN", message, 403)


def not_found(message: str = "资源不存在") -> ApiError:
    return ApiError("NOT_FOUND", message, 404)


def not_a_member(message: str = "你不在该会话中") -> ApiError:
    return ApiError("NOT_A_MEMBER", message, 403)


def validation_error(message: str = "请求参数校验失败", details: Any = None) -> ApiError:
    return ApiError("VALIDATION_ERROR", message, 400, details)


def conflict(message: str = "资源冲突") -> ApiError:
    return ApiError("CONFLICT", message, 409)


def rate_limited(message: str = "请求过于频繁，请稍后再试") -> ApiError:
    return ApiError("RATE_LIMITED", message, 429)
