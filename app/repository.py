"""Acesso a dados de pagamentos e do histórico de eventos."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

# Colunas que o fluxo de pagamento pode atualizar junto de uma transição.
_UPDATABLE = {"gateway_id", "gateway_status", "pix_code", "failure_reason"}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_payment_id() -> str:
    return f"pay_{uuid.uuid4().hex}"


class PaymentRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # -- escrita -----------------------------------------------------------
    def insert(self, payment: dict[str, Any]) -> None:
        """Insere o pagamento e o evento inicial na mesma transação.

        Levanta sqlite3.IntegrityError se a idempotency_key já existir.
        """
        now = utcnow()
        with self.conn:
            self.conn.execute(
                """INSERT INTO payments
                   (id, idempotency_key, request_hash, amount_cents, currency, method,
                    status, description, reference, customer_name, customer_email,
                    created_at, updated_at)
                   VALUES (:id, :idempotency_key, :request_hash, :amount_cents, :currency,
                           :method, 'pending', :description, :reference, :customer_name,
                           :customer_email, :now, :now)""",
                {**payment, "now": now},
            )
            self._add_event(payment["id"], None, "pending", "api", "payment created", now)

    def transition(
        self,
        payment_id: str,
        from_status: str,
        to_status: str,
        source: str,
        detail: str | None = None,
        **fields: Any,
    ) -> bool:
        """Muda o status de forma atômica (compare-and-swap).

        Retorna False se o pagamento não estava mais em `from_status`
        (por exemplo, outra requisição concorrente já o alterou).
        """
        unknown = set(fields) - _UPDATABLE
        if unknown:
            raise ValueError(f"colunas não permitidas: {sorted(unknown)}")
        now = utcnow()
        assignments = ["status = :to_status", "updated_at = :now"]
        assignments += [f"{name} = :{name}" for name in fields]
        params = {
            "to_status": to_status,
            "now": now,
            "id": payment_id,
            "from_status": from_status,
            **fields,
        }
        with self.conn:
            cursor = self.conn.execute(
                f"UPDATE payments SET {', '.join(assignments)} "  # nomes vêm da allowlist
                "WHERE id = :id AND status = :from_status",
                params,
            )
            if cursor.rowcount == 0:
                return False
            self._add_event(payment_id, from_status, to_status, source, detail, now)
        return True

    def _add_event(
        self,
        payment_id: str,
        from_status: str | None,
        to_status: str,
        source: str,
        detail: str | None,
        created_at: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO payment_events
               (payment_id, from_status, to_status, source, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (payment_id, from_status, to_status, source, detail, created_at),
        )

    # -- leitura -----------------------------------------------------------
    def get(self, payment_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM payments WHERE id = ?", (payment_id,)
        ).fetchone()

    def get_by_idempotency_key(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM payments WHERE idempotency_key = ?", (key,)
        ).fetchone()

    def list(
        self,
        *,
        status: str | None,
        method: str | None,
        reference: str | None,
        created_from: str | None,
        created_to: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[sqlite3.Row], int]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (("status", status), ("method", method), ("reference", reference)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if created_from is not None:
            clauses.append("created_at >= ?")
            params.append(created_from)
        if created_to is not None:
            clauses.append("created_at <= ?")
            params.append(created_to)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        total = self.conn.execute(
            f"SELECT COUNT(*) FROM payments {where}", params
        ).fetchone()[0]
        rows = self.conn.execute(
            f"SELECT * FROM payments {where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return rows, total

    def events(self, payment_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM payment_events WHERE payment_id = ? ORDER BY id ASC",
            (payment_id,),
        ).fetchall()
