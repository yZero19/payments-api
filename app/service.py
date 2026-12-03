"""Regras de negócio: criação, cancelamento e estorno de pagamentos."""
from __future__ import annotations

import logging
import sqlite3
from typing import Any

from .config import Config
from .errors import ApiError
from .gateway import GatewayClient, GatewayError
from .repository import PaymentRepository, new_payment_id
from .validation import request_fingerprint

log = logging.getLogger("payments.service")

# Máquina de estados: de -> estados permitidos.
TRANSITIONS: dict[str, set[str]] = {
    "pending": {"approved", "declined", "failed", "cancelled", "expired"},
    "approved": {"refunded"},
    "declined": set(),
    "failed": set(),
    "cancelled": set(),
    "refunded": set(),
    "expired": set(),
}

# Status que o gateway pode devolver na criação -> status interno.
_GATEWAY_CREATE_STATUS = {
    "pending": "pending",
    "approved": "approved",
    "declined": "declined",
    "failed": "failed",
}


def payment_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "status": row["status"],
        "amount": row["amount_cents"] / 100,
        "currency": row["currency"],
        "method": row["method"],
        "description": row["description"],
        "reference": row["reference"],
        "customer_name": row["customer_name"],
        "customer_email": row["customer_email"],
        "pix_code": row["pix_code"],
        "failure_reason": row["failure_reason"],
        "gateway": {"id": row["gateway_id"], "status": row["gateway_status"]},
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def event_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "from_status": row["from_status"],
        "to_status": row["to_status"],
        "source": row["source"],
        "detail": row["detail"],
        "created_at": row["created_at"],
    }


class PaymentService:
    def __init__(self, repo: PaymentRepository, gateway: GatewayClient, config: Config) -> None:
        self.repo = repo
        self.gateway = gateway
        self.config = config

    # -- criação -----------------------------------------------------------
    def create(self, clean: dict[str, Any], idempotency_key: str | None) -> tuple[sqlite3.Row, bool]:
        """Cria o pagamento. Retorna (linha, criado_agora)."""
        fingerprint = request_fingerprint(clean)

        if idempotency_key:
            existing = self.repo.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                return self._replay(existing, fingerprint), False

        payment_id = new_payment_id()
        try:
            self.repo.insert({
                "id": payment_id,
                "idempotency_key": idempotency_key,
                "request_hash": fingerprint,
                "amount_cents": clean["amount_cents"],
                "currency": clean["currency"],
                "method": clean["method"],
                "description": clean["description"],
                "reference": clean["reference"],
                "customer_name": clean["customer_name"],
                "customer_email": clean["customer_email"],
            })
        except sqlite3.IntegrityError:
            # Requisição concorrente com a mesma chave venceu a corrida.
            existing = self.repo.get_by_idempotency_key(idempotency_key) if idempotency_key else None
            if existing is None:
                raise
            return self._replay(existing, fingerprint), False

        try:
            result = self.gateway.create_payment(
                amount=clean["amount_cents"] / 100,
                currency=clean["currency"],
                method=clean["method"],
                reference=clean["reference"],
                description=clean["description"],
                simulate_status=clean["simulate_status"],
            )
            new_status = _GATEWAY_CREATE_STATUS.get(result.status)
            if new_status is None:
                raise GatewayError("invalid_response", f"status inesperado na criação: {result.status!r}")
        except GatewayError as exc:
            log.warning("gateway failure on create", extra={"payment_id": payment_id, "kind": exc.kind})
            api_error = exc.to_api_error(payment_id)
            self.repo.transition(
                payment_id, "pending", "failed", "gateway",
                f"gateway error: {exc.kind}", failure_reason=api_error.code,
            )
            raise api_error from exc

        if new_status == "pending":
            # Continua pendente: só registra os dados do gateway (sem mudar de estado).
            with self.repo.conn:
                self.repo.conn.execute(
                    "UPDATE payments SET gateway_id = ?, gateway_status = ?, pix_code = ? WHERE id = ?",
                    (result.id, result.status, result.pix_code, payment_id),
                )
        else:
            self.repo.transition(
                payment_id, "pending", new_status, "gateway", f"gateway returned {result.status}",
                gateway_id=result.id, gateway_status=result.status, pix_code=result.pix_code,
            )
        return self.repo.get(payment_id), True

    @staticmethod
    def _replay(existing: sqlite3.Row, fingerprint: str) -> sqlite3.Row:
        if existing["request_hash"] != fingerprint:
            raise ApiError(
                409, "idempotency_key_conflict",
                "Esta Idempotency-Key já foi usada com um corpo de requisição diferente.",
            )
        return existing

    # -- consulta ----------------------------------------------------------
    def get(self, payment_id: str) -> sqlite3.Row:
        row = self.repo.get(payment_id)
        if row is None:
            raise ApiError(404, "payment_not_found", "Pagamento não encontrado.")
        return row

    # -- ações -------------------------------------------------------------
    def cancel(self, payment_id: str, reason: str | None) -> sqlite3.Row:
        return self._act(payment_id, "cancel", required="pending", target="cancelled", reason=reason)

    def refund(self, payment_id: str, reason: str | None) -> sqlite3.Row:
        return self._act(payment_id, "refund", required="approved", target="refunded", reason=reason)

    def _act(self, payment_id: str, action: str, *, required: str, target: str, reason: str | None) -> sqlite3.Row:
        row = self.get(payment_id)
        if target not in TRANSITIONS[row["status"]] or row["status"] != required:
            raise ApiError(
                409, "invalid_state_transition",
                f"Não é possível executar '{action}' em um pagamento com status '{row['status']}'.",
                {"current_status": row["status"], "required_status": required},
            )
        if not row["gateway_id"]:
            raise ApiError(409, "payment_not_synced", "O pagamento ainda não possui registro no gateway.")

        try:
            self.gateway.run_action(row["gateway_id"], action, expected_status=target, reason=reason)
        except GatewayError as exc:
            log.warning("gateway failure on action", extra={"payment_id": payment_id, "action": action, "kind": exc.kind})
            raise exc.to_api_error(payment_id) from exc

        changed = self.repo.transition(
            payment_id, required, target, "api",
            f"{action} requested" + (f": {reason}" if reason else ""),
            gateway_status=target,
        )
        if not changed:
            raise ApiError(409, "invalid_state_transition", "O pagamento foi alterado por outra requisição.")
        return self.repo.get(payment_id)
