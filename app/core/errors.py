from collections.abc import Mapping
from typing import Any, cast

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.headers = headers


def unauthorized() -> AppError:
    return AppError("not_authenticated", "Sign in to continue.", 401)


def invalid_credentials() -> AppError:
    return AppError("invalid_credentials", "The sign-in details are not correct.", 401)


def invalid_code() -> AppError:
    return AppError("invalid_code", "The code is wrong or has expired.", 400)


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    return JSONResponse(
        {"error": error, "request_id": request_id},
        status_code=status_code,
        headers=headers,
    )


async def handle_app_error(_: Request, exception: Exception) -> JSONResponse:
    error = cast(AppError, exception)
    return error_response(error.status_code, error.code, error.message, headers=error.headers)


async def handle_http_error(_: Request, exception: Exception) -> JSONResponse:
    error = cast(HTTPException, exception)
    codes = {404: "not_found", 405: "method_not_allowed"}
    return error_response(
        error.status_code,
        codes.get(error.status_code, "http_error"),
        str(error.detail),
        headers=error.headers,
    )


async def handle_validation_error(_: Request, exception: Exception) -> JSONResponse:
    error = cast(RequestValidationError, exception)
    details = [
        {"field": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
        for item in error.errors()
    ]
    return error_response(422, "validation_error", "Check the request fields.", details)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
