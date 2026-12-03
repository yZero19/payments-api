"""Gateway falso que imita o contrato documentado do Juntos Se Faz (staging).

Comportamentos reproduzidos da documentação:
- Authorization: Bearer <token>; 401 {"error":"invalid_token"} se inválido.
- POST /payments: valida apenas `amount` (422 invalid_amount); `status` aceita
  pending/approved/declined/failed, qualquer outro valor vira pending;
  devolve pix_code quando method == "pix".
- POST /payments/:id/<ação>: devolve o status da ação sem validar estado anterior.
- Respostas simuladas e sem persistência.

Também permite injetar falhas para testar o tratamento de erros.
"""
from __future__ import annotations

import logging
import math
import threading
import time
import uuid

from flask import Flask, jsonify, request
from werkzeug.serving import make_server

ACTION_STATUS = {
    "approve": "approved", "decline": "declined", "cancel": "cancelled",
    "capture": "captured", "refund": "refunded", "expire": "expired",
    "retry": "pending", "confirm": "confirmed",
}


class FakeGateway:
    def __init__(self, token: str = "test-gateway-token") -> None:
        self.token = token
        self.calls: list[dict] = []
        self.fail_mode: str | None = None  # 'http500' | 'http401' | 'http429' | 'timeout' | 'badjson' | 'nostatus' | 'wrongstatus'
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        self.app = Flask("fake-gateway")
        self._register()
        self._server = make_server("127.0.0.1", 0, self.app, threaded=True)
        self.port = self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/gateway/api/v1"

    def start(self) -> "FakeGateway":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._thread.join(timeout=5)

    def reset(self) -> None:
        self.calls.clear()
        self.fail_mode = None

    def _register(self) -> None:
        app = self.app

        @app.before_request
        def _auth_and_faults():
            self.calls.append({
                "method": request.method, "path": request.path,
                "auth": request.headers.get("Authorization"),
                "json": request.get_json(silent=True),
            })
            if request.headers.get("Authorization") != f"Bearer {self.token}":
                return jsonify({"error": "invalid_token"}), 401
            mode = self.fail_mode
            if mode == "http500":
                return jsonify({"error": "request_error"}), 500
            if mode == "http401":
                return jsonify({"error": "invalid_token"}), 401
            if mode == "http429":
                return jsonify({"error": "rate_limited"}), 429
            if mode == "timeout":
                time.sleep(2)
            if mode == "badjson":
                return "<html>oops</html>", 200
            return None

        @app.post("/gateway/api/v1/payments")
        def create():
            body = request.get_json(silent=True) or {}
            amount = body.get("amount")
            if amount is not None and (
                isinstance(amount, bool) or not isinstance(amount, (int, float))
                or not math.isfinite(amount) or amount <= 0
            ):
                return jsonify({"error": "invalid_amount"}), 422
            status = body.get("status")
            status = status if status in ("pending", "approved", "declined", "failed") else "pending"
            gid = f"payments_{uuid.uuid4().hex[:16]}"
            payload = {**body, "id": gid, "type": "payments", "status": status,
                       "environment": "staging", "simulated": True,
                       "created_at": "2026-01-01T12:00:00.000Z"}
            if self.fail_mode == "nostatus":
                payload.pop("status")
            if self.fail_mode == "weirdstatus":
                payload["status"] = "updated"
            if body.get("method") == "pix":
                payload["pix_code"] = f"SIMULATED_PIX_NOT_PAYABLE_{gid}"
            return jsonify(payload), 201

        @app.post("/gateway/api/v1/payments/<gid>/<action>")
        def act(gid, action):
            if action not in ACTION_STATUS:
                return jsonify({"error": "endpoint_not_found"}), 404
            status = ACTION_STATUS[action]
            if self.fail_mode == "wrongstatus":
                status = "pending"
            return jsonify({"id": gid, "type": "payments", "status": status,
                            "environment": "staging", "simulated": True,
                            "created_at": "2026-01-01T12:00:00.000Z"})
