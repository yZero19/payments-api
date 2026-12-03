"""Fábrica da aplicação Flask."""
from __future__ import annotations

import logging
import re
import time
import uuid

from flask import Flask, Response, g, jsonify, request
from werkzeug.exceptions import HTTPException

from . import db
from .config import Config
from .errors import ApiError
from .gateway import GatewayClient
from .logging_utils import configure_logging
from .openapi import build_spec
from .routes import api

log = logging.getLogger("payments.http")

SWAGGER_UI_VERSION = "5.17.14"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_DOCS_HTML = f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <title>Payments API — Swagger UI</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_UI_VERSION}/swagger-ui.css">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_UI_VERSION}/swagger-ui-bundle.js"></script>
  <script src="/docs/init.js"></script>
</body>
</html>"""

_DOCS_INIT_JS = (
    "window.ui = SwaggerUIBundle({url: '/openapi.json', dom_id: '#swagger-ui', "
    "deepLinking: true, persistAuthorization: true, tryItOutEnabled: true});"
)


def create_app(config: Config | None = None, gateway: GatewayClient | None = None) -> Flask:
    config = config or Config.from_env()
    config.validate()
    configure_logging(config.log_level)

    app = Flask(__name__)
    app.config["APP_CONFIG"] = config
    app.config["MAX_CONTENT_LENGTH"] = config.max_body_bytes
    app.json.sort_keys = False
    app.json.ensure_ascii = False

    app.extensions["gateway"] = gateway or GatewayClient(
        config.gateway_base_url, config.gateway_token, config.gateway_timeout
    )
    db.register(app, config.database_path)
    app.register_blueprint(api)
    spec = build_spec()

    # -- rotas públicas ----------------------------------------------------
    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    @app.get("/openapi.json")
    def openapi():
        return jsonify(spec)

    @app.get("/docs")
    def docs():
        return Response(_DOCS_HTML, mimetype="text/html")

    @app.get("/docs/init.js")
    def docs_init():
        return Response(_DOCS_INIT_JS, mimetype="application/javascript")

    # -- ciclo da requisição -----------------------------------------------
    @app.before_request
    def _start() -> None:
        g.started = time.perf_counter()
        incoming = request.headers.get("X-Request-Id", "")
        g.request_id = incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex

    @app.after_request
    def _finish(response: Response) -> Response:
        response.headers["X-Request-Id"] = g.get("request_id", "-")
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/docs"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "img-src 'self' data: https://cdn.jsdelivr.net; connect-src 'self'"
            )
        else:
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
            response.headers["Cache-Control"] = "no-store"
        started = g.get("started")
        log.info("request", extra={
            "request_id": g.get("request_id"), "method": request.method, "path": request.path,
            "status": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1) if started else None,
        })
        return response

    # -- erros -------------------------------------------------------------
    @app.errorhandler(ApiError)
    def _api_error(exc: ApiError):
        return jsonify(exc.to_body()), exc.status, exc.headers

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException):
        mapping = {
            404: ("not_found", "Recurso não encontrado."),
            405: ("method_not_allowed", "Método não permitido para este recurso."),
            413: ("payload_too_large", "O corpo da requisição excede o limite permitido."),
        }
        code, message = mapping.get(exc.code or 500, ("http_error", exc.description or "Erro na requisição."))
        headers = {"Allow": ", ".join(sorted(exc.valid_methods))} if getattr(exc, "valid_methods", None) else {}
        return jsonify({"error": {"code": code, "message": message}}), exc.code or 500, headers

    @app.errorhandler(Exception)
    def _unexpected(exc: Exception):
        log.exception("unhandled error", extra={"request_id": g.get("request_id")})
        return jsonify({"error": {"code": "internal_error", "message": "Erro interno do servidor."}}), 500

    return app
