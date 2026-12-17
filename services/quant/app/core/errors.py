from __future__ import annotations


class AppError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class NotFound(AppError):
    def __init__(self, message: str, details: dict | None = None):
        super().__init__("NOT_FOUND", message, 404, details)


class ValidationFailed(AppError):
    def __init__(self, message: str, details: dict | None = None):
        super().__init__("VALIDATION_ERROR", message, 422, details)


class Conflict(AppError):
    def __init__(self, message: str, details: dict | None = None, code: str = "CONFLICT"):
        super().__init__(code, message, 409, details)


class OkxError(AppError):
    def __init__(self, message: str, code: str = "OKX_ERROR", details: dict | None = None, status_code: int = 502):
        super().__init__(code, message, status_code, details)