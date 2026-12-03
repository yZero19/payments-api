"""Autenticação por chave de API (Bearer) com comparação em tempo constante."""
from __future__ import annotations

import hmac
from functools import wraps

from flask import current_app, request

from .errors import ApiError


def require_api_key(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        expected = current_app.config["APP_CONFIG"].api_key
        valid = scheme.lower() == "bearer" and hmac.compare_digest(
            token.strip().encode("utf-8"), expected.encode("utf-8")
        )
        if not valid:
            raise ApiError(
                401, "unauthorized", "Chave de API ausente ou inválida.",
                headers={"WWW-Authenticate": 'Bearer realm="payments-api"'},
            )
        return view(*args, **kwargs)

    return wrapper
