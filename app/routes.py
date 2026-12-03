"""Endpoints HTTP. Finos: validam entrada, delegam ao serviço e serializam."""
from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request

from . import validation
from .auth import require_api_key
from .db import get_db
from .errors import ApiError
from .repository import PaymentRepository
from .service import PaymentService, event_to_dict, payment_to_dict

api = Blueprint("api", __name__, url_prefix="/api/v1")


def _service() -> PaymentService:
    return PaymentService(
        PaymentRepository(get_db()),
        current_app.extensions["gateway"],
        current_app.config["APP_CONFIG"],
    )


def _json_body() -> dict:
    if request.mimetype != "application/json":
        raise ApiError(415, "unsupported_media_type", "Envie o corpo com Content-Type: application/json.")
    return validation.parse_json_body(request.get_data())


def _optional_reason() -> str | None:
    """Cancel/refund aceitam corpo opcional `{ "reason": "..." }`."""
    if not request.get_data():
        return None
    data = _json_body()
    unknown = set(data) - {"reason"}
    errors = [{"field": name, "message": "campo desconhecido"} for name in sorted(unknown)]
    reason = data.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason.strip()) > 200):
        errors.append({"field": "reason", "message": "deve ser um texto de até 200 caracteres"})
    if errors:
        raise ApiError(422, "validation_error", "Dados inválidos.", errors)
    return reason.strip() if isinstance(reason, str) and reason.strip() else None


@api.post("/payments")
@require_api_key
def create_payment():
    config = current_app.config["APP_CONFIG"]
    clean = validation.validate_create_payment(_json_body(), allow_simulation=config.sandbox_simulation)
    key = validation.validate_idempotency_key(request.headers.get("Idempotency-Key"))
    row, created = _service().create(clean, key)
    response = jsonify(payment_to_dict(row))
    response.status_code = 201 if created else 200
    if created:
        response.headers["Location"] = f"/api/v1/payments/{row['id']}"
    else:
        response.headers["Idempotent-Replayed"] = "true"
    return response


@api.get("/payments")
@require_api_key
def list_payments():
    params = validation.validate_list_params(request.args)
    rows, total = PaymentRepository(get_db()).list(**params)
    return jsonify({
        "data": [payment_to_dict(r) for r in rows],
        "pagination": {"total": total, "limit": params["limit"], "offset": params["offset"]},
    })


@api.get("/payments/<payment_id>")
@require_api_key
def get_payment(payment_id: str):
    return jsonify(payment_to_dict(_service().get(payment_id)))


@api.get("/payments/<payment_id>/events")
@require_api_key
def list_events(payment_id: str):
    service = _service()
    service.get(payment_id)  # 404 se não existir
    events = service.repo.events(payment_id)
    return jsonify({"data": [event_to_dict(e) for e in events]})


@api.post("/payments/<payment_id>/cancel")
@require_api_key
def cancel_payment(payment_id: str):
    return jsonify(payment_to_dict(_service().cancel(payment_id, _optional_reason())))


@api.post("/payments/<payment_id>/refund")
@require_api_key
def refund_payment(payment_id: str):
    return jsonify(payment_to_dict(_service().refund(payment_id, _optional_reason())))
