"""Validação e normalização do corpo e dos parâmetros de requisição."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import ApiError

SUPPORTED_CURRENCIES = ("BRL",)
SUPPORTED_METHODS = ("pix",)
SIMULATABLE_STATUSES = ("approved", "declined", "failed")
PAYMENT_STATUSES = ("pending", "approved", "declined", "failed", "cancelled", "refunded", "expired")

MAX_AMOUNT = Decimal("1000000.00")
_CENT = Decimal("0.01")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
_REFERENCE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")

_CREATE_FIELDS = {
    "amount", "currency", "method", "description", "reference",
    "customer_name", "customer_email", "simulate_status",
}


def _reject_constant(name: str) -> None:
    raise ValueError(f"constante JSON inválida: {name}")


def parse_json_body(raw: bytes) -> dict[str, Any]:
    """Decodifica o JSON mantendo decimais exatos (sem float) e rejeitando NaN/Infinity."""
    try:
        data = json.loads(raw.decode("utf-8"), parse_float=Decimal, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise ApiError(400, "invalid_json", "O corpo da requisição não é um JSON válido.") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "O corpo da requisição deve ser um objeto JSON.")
    return data


def _optional_text(data: dict, field: str, max_len: int, errors: list, pattern=None) -> str | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        errors.append({"field": field, "message": "deve ser um texto"})
        return None
    value = value.strip()
    if not value:
        return None
    if len(value) > max_len:
        errors.append({"field": field, "message": f"deve ter no máximo {max_len} caracteres"})
        return None
    if pattern is not None and not pattern.match(value):
        errors.append({"field": field, "message": "formato inválido"})
        return None
    return value


def _validate_amount(value: Any, errors: list) -> int | None:
    if value is None:
        errors.append({"field": "amount", "message": "é obrigatório"})
        return None
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        errors.append({"field": "amount", "message": "deve ser um número"})
        return None
    try:
        amount = Decimal(value)
        if amount <= 0:
            errors.append({"field": "amount", "message": "deve ser maior que zero"})
            return None
        if amount > MAX_AMOUNT:
            errors.append({"field": "amount", "message": f"deve ser no máximo {MAX_AMOUNT}"})
            return None
        if amount != amount.quantize(_CENT):
            errors.append({"field": "amount", "message": "deve ter no máximo 2 casas decimais"})
            return None
        return int(amount * 100)
    except InvalidOperation:
        errors.append({"field": "amount", "message": "valor numérico inválido"})
        return None


def validate_create_payment(data: dict[str, Any], *, allow_simulation: bool) -> dict[str, Any]:
    errors: list[dict[str, str]] = []

    for unknown in sorted(set(data) - _CREATE_FIELDS):
        errors.append({"field": unknown, "message": "campo desconhecido"})

    amount_cents = _validate_amount(data.get("amount"), errors)

    currency = data.get("currency", "BRL")
    if currency not in SUPPORTED_CURRENCIES:
        errors.append({"field": "currency", "message": f"deve ser um de: {', '.join(SUPPORTED_CURRENCIES)}"})

    method = data.get("method", "pix")
    if method not in SUPPORTED_METHODS:
        errors.append({"field": "method", "message": f"deve ser um de: {', '.join(SUPPORTED_METHODS)}"})

    description = _optional_text(data, "description", 200, errors)
    reference = _optional_text(data, "reference", 64, errors, _REFERENCE_RE)
    customer_name = _optional_text(data, "customer_name", 100, errors)
    customer_email = _optional_text(data, "customer_email", 254, errors, _EMAIL_RE)

    simulate_status = data.get("simulate_status")
    if simulate_status is not None:
        if not allow_simulation:
            errors.append({"field": "simulate_status", "message": "desabilitado neste ambiente"})
        elif simulate_status not in SIMULATABLE_STATUSES:
            errors.append({"field": "simulate_status", "message": f"deve ser um de: {', '.join(SIMULATABLE_STATUSES)}"})

    if errors:
        raise ApiError(422, "validation_error", "Dados inválidos.", errors)

    return {
        "amount_cents": amount_cents,
        "currency": currency,
        "method": method,
        "description": description,
        "reference": reference,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "simulate_status": simulate_status,
    }


def request_fingerprint(clean: dict[str, Any]) -> str:
    """Hash estável do payload, usado para detectar reutilização indevida da Idempotency-Key."""
    canonical = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not _IDEMPOTENCY_RE.match(value):
        raise ApiError(
            422, "validation_error", "Idempotency-Key inválida.",
            [{"field": "Idempotency-Key", "message": "use de 8 a 64 caracteres: letras, números, . _ : -"}],
        )
    return value


def _parse_instant(name: str, value: str, errors: list) -> str | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        errors.append({"field": name, "message": "use data/hora ISO 8601, ex.: 2026-12-03T10:00:00Z"})
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def validate_list_params(args) -> dict[str, Any]:
    errors: list[dict[str, str]] = []

    status = args.get("status")
    if status is not None and status not in PAYMENT_STATUSES:
        errors.append({"field": "status", "message": f"deve ser um de: {', '.join(PAYMENT_STATUSES)}"})
    method = args.get("method")
    if method is not None and method not in SUPPORTED_METHODS:
        errors.append({"field": "method", "message": f"deve ser um de: {', '.join(SUPPORTED_METHODS)}"})
    reference = args.get("reference")
    if reference is not None and not _REFERENCE_RE.match(reference):
        errors.append({"field": "reference", "message": "formato inválido"})

    def integer(name: str, default: int, low: int, high: int | None) -> int:
        raw = args.get(name)
        if raw is None:
            return default
        try:
            number = int(raw)
        except ValueError:
            errors.append({"field": name, "message": "deve ser um inteiro"})
            return default
        if number < low or (high is not None and number > high):
            bound = f"entre {low} e {high}" if high is not None else f"maior ou igual a {low}"
            errors.append({"field": name, "message": f"deve ser {bound}"})
            return default
        return number

    limit = integer("limit", 20, 1, 100)
    offset = integer("offset", 0, 0, None)

    created_from = created_to = None
    if args.get("created_from"):
        created_from = _parse_instant("created_from", args["created_from"], errors)
    if args.get("created_to"):
        created_to = _parse_instant("created_to", args["created_to"], errors)
    if created_from and created_to and created_from > created_to:
        errors.append({"field": "created_from", "message": "deve ser anterior a created_to"})

    if errors:
        raise ApiError(422, "validation_error", "Parâmetros de consulta inválidos.", errors)

    return {
        "status": status, "method": method, "reference": reference,
        "created_from": created_from, "created_to": created_to,
        "limit": limit, "offset": offset,
    }
