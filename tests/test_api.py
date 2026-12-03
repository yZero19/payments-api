import json
import os
import tempfile
import unittest

from app import create_app
from app.config import Config, ConfigError
from app.gateway import GatewayClient
from tests.fake_gateway import FakeGateway

API_KEY = "test-api-key-0123456789abcdef"
GATEWAY_TOKEN = "test-gateway-token"
AUTH = {"Authorization": f"Bearer {API_KEY}"}


class ApiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gateway = FakeGateway(GATEWAY_TOKEN).start()

    @classmethod
    def tearDownClass(cls):
        cls.gateway.stop()

    def setUp(self):
        self.gateway.reset()
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.config = Config(
            api_key=API_KEY,
            gateway_base_url=self.gateway.base_url,
            gateway_token=GATEWAY_TOKEN,
            gateway_timeout=0.5,
            database_path=os.path.join(self._tmp.name, "test.db"),
            sandbox_simulation=True,
            log_level="CRITICAL",
        )
        self.app = create_app(self.config)
        self.client = self.app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    # helpers
    def post(self, path, body=None, headers=None, raw=None, content_type="application/json"):
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        return self.client.post(path, data=data, content_type=content_type, headers={**AUTH, **(headers or {})})

    def create(self, **overrides):
        body = {"amount": 39.9, "reference": "pedido-1", **overrides}
        return self.post("/api/v1/payments", body)


class TestAuthAndHealth(ApiTestCase):
    def test_health_is_public(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"status": "ok"})

    def test_requires_api_key(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": API_KEY}, {"Authorization": "Basic abc"}):
            res = self.client.get("/api/v1/payments", headers=headers)
            self.assertEqual(res.status_code, 401, headers)
            self.assertEqual(res.get_json()["error"]["code"], "unauthorized")
            self.assertIn("Bearer", res.headers["WWW-Authenticate"])

    def test_unknown_route_and_method_use_error_format(self):
        res = self.client.get("/nope")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.get_json()["error"]["code"], "not_found")
        res = self.client.delete("/api/v1/payments", headers=AUTH)
        self.assertEqual(res.status_code, 405)
        self.assertEqual(res.get_json()["error"]["code"], "method_not_allowed")

    def test_security_headers(self):
        res = self.client.get("/health", headers={"X-Request-Id": "abc-123"})
        self.assertEqual(res.headers["X-Request-Id"], "abc-123")
        self.assertEqual(res.headers["X-Content-Type-Options"], "nosniff")
        res = self.client.get("/health", headers={"X-Request-Id": "bad id; <script>"})
        self.assertRegex(res.headers["X-Request-Id"], r"^[0-9a-f]{32}$")


class TestConfig(unittest.TestCase):
    def test_missing_secrets_fail_fast(self):
        with self.assertRaises(ConfigError):
            create_app(Config(api_key="", gateway_base_url="http://x", gateway_token=""))

    def test_short_api_key_rejected(self):
        with self.assertRaises(ConfigError):
            Config(api_key="short", gateway_base_url="http://x", gateway_token="t").validate()

    def test_gateway_client_repr_hides_token(self):
        self.assertNotIn("secret-token", repr(GatewayClient("http://x", "secret-token")))


class TestCreatePayment(ApiTestCase):
    def test_creates_pending_pix_payment(self):
        res = self.create(description="E-book", customer_name="Maria", customer_email="maria@example.com")
        self.assertEqual(res.status_code, 201)
        body = res.get_json()
        self.assertTrue(body["id"].startswith("pay_"))
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["amount"], 39.9)
        self.assertEqual(body["currency"], "BRL")
        self.assertEqual(body["method"], "pix")
        self.assertTrue(body["pix_code"].startswith("SIMULATED_PIX"))
        self.assertTrue(body["gateway"]["id"].startswith("payments_"))
        self.assertEqual(res.headers["Location"], f"/api/v1/payments/{body['id']}")

    def test_sends_expected_request_to_gateway(self):
        self.create()
        call = self.gateway.calls[-1]
        self.assertEqual(call["auth"], f"Bearer {GATEWAY_TOKEN}")
        self.assertEqual(call["json"]["amount"], 39.9)
        self.assertEqual(call["json"]["currency"], "BRL")
        self.assertEqual(call["json"]["method"], "pix")
        self.assertEqual(call["json"]["reference"], "pedido-1")

    def test_persisted_and_retrievable(self):
        created = self.create().get_json()
        res = self.client.get(f"/api/v1/payments/{created['id']}", headers=AUTH)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), created)

    def test_simulated_statuses(self):
        for status in ("approved", "declined", "failed"):
            res = self.create(simulate_status=status)
            self.assertEqual(res.status_code, 201)
            self.assertEqual(res.get_json()["status"], status)

    def test_simulation_can_be_disabled(self):
        cfg = Config(**{**self.config.__dict__, "sandbox_simulation": False})
        app = create_app(cfg)
        res = app.test_client().post("/api/v1/payments", json={"amount": 5, "simulate_status": "approved"}, headers=AUTH)
        self.assertEqual(res.status_code, 422)

    def test_integer_amount_and_cents_precision(self):
        self.assertEqual(self.create(amount=10).get_json()["amount"], 10)
        self.assertEqual(self.create(amount=0.1).get_json()["amount"], 0.1)
        self.assertEqual(self.create(amount=19.99).get_json()["amount"], 19.99)

    def test_event_history_recorded(self):
        pid = self.create(simulate_status="approved").get_json()["id"]
        events = self.client.get(f"/api/v1/payments/{pid}/events", headers=AUTH).get_json()["data"]
        self.assertEqual([(e["from_status"], e["to_status"]) for e in events],
                         [(None, "pending"), ("pending", "approved")])


class TestValidation(ApiTestCase):
    def assert_422(self, res, field):
        self.assertEqual(res.status_code, 422, res.get_data(as_text=True))
        body = res.get_json()["error"]
        self.assertEqual(body["code"], "validation_error")
        self.assertIn(field, [d["field"] for d in body["details"]])

    def test_invalid_amounts(self):
        for amount in (0, -1, 1.234, "10", True, None, [], 1000000.01, 10**30):
            body = {} if amount is None else {"amount": amount}
            self.assert_422(self.post("/api/v1/payments", body), "amount")

    def test_nan_and_infinity_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            res = self.post("/api/v1/payments", raw=f'{{"amount": {literal}}}')
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.get_json()["error"]["code"], "invalid_json")

    def test_rejects_unknown_and_invalid_fields(self):
        self.assert_422(self.create(admin=True), "admin")
        self.assert_422(self.create(currency="USD"), "currency")
        self.assert_422(self.create(method="boleto"), "method")
        self.assert_422(self.create(customer_email="not-an-email"), "customer_email")
        self.assert_422(self.create(reference="has space"), "reference")
        self.assert_422(self.create(description="x" * 201), "description")
        self.assert_422(self.create(simulate_status="refunded"), "simulate_status")
        self.assert_422(self.create(customer_name=123), "customer_name")

    def test_reports_all_errors_at_once(self):
        res = self.post("/api/v1/payments", {"amount": -1, "currency": "USD", "x": 1})
        self.assertEqual(len(res.get_json()["error"]["details"]), 3)

    def test_malformed_json_and_wrong_shape(self):
        self.assertEqual(self.post("/api/v1/payments", raw="{oops").status_code, 400)
        self.assertEqual(self.post("/api/v1/payments", raw="[1,2]").status_code, 400)
        self.assertEqual(self.post("/api/v1/payments", raw=b"\xff\xfe".decode("latin1")).status_code, 400)

    def test_content_type_and_size_limits(self):
        res = self.post("/api/v1/payments", raw='{"amount": 1}', content_type="text/plain")
        self.assertEqual(res.status_code, 415)
        res = self.post("/api/v1/payments", raw=json.dumps({"amount": 1, "description": "x" * 40000}))
        self.assertEqual(res.status_code, 413)
        self.assertEqual(res.get_json()["error"]["code"], "payload_too_large")

    def test_nothing_sent_to_gateway_when_invalid(self):
        self.create(amount=-5)
        self.assertEqual(self.gateway.calls, [])

    def test_sql_injection_is_inert(self):
        res = self.create(reference="x'; DROP TABLE payments;--")
        self.assert_422(res, "reference")
        res = self.client.get("/api/v1/payments?reference=x%27%20OR%20%271%27=%271", headers=AUTH)
        self.assertEqual(res.status_code, 422)
        res = self.client.get("/api/v1/payments/pay_x' OR '1'='1", headers=AUTH)
        self.assertEqual(res.status_code, 404)


class TestGatewayFailures(ApiTestCase):
    def assert_failed_and_persisted(self, res, http, code):
        self.assertEqual(res.status_code, http, res.get_data(as_text=True))
        err = res.get_json()["error"]
        self.assertEqual(err["code"], code)
        pid = err["details"]["payment_id"]
        row = self.client.get(f"/api/v1/payments/{pid}", headers=AUTH).get_json()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["failure_reason"], code)
        events = self.client.get(f"/api/v1/payments/{pid}/events", headers=AUTH).get_json()["data"]
        self.assertEqual(events[-1]["to_status"], "failed")
        return err

    def test_gateway_5xx(self):
        self.gateway.fail_mode = "http500"
        self.assert_failed_and_persisted(self.create(), 502, "gateway_unavailable")

    def test_gateway_rejects_our_token(self):
        self.gateway.fail_mode = "http401"
        err = self.assert_failed_and_persisted(self.create(), 502, "gateway_auth_error")
        self.assertEqual(err["details"]["gateway_error"], "invalid_token")
        self.assertNotIn(GATEWAY_TOKEN, json.dumps(err))

    def test_gateway_rate_limit(self):
        self.gateway.fail_mode = "http429"
        res = self.create()
        self.assert_failed_and_persisted(res, 503, "gateway_rate_limited")
        self.assertEqual(res.headers["Retry-After"], "5")

    def test_gateway_timeout(self):
        self.gateway.fail_mode = "timeout"
        self.assert_failed_and_persisted(self.create(), 504, "gateway_timeout")

    def test_gateway_invalid_responses(self):
        for mode in ("badjson", "nostatus", "weirdstatus"):
            self.gateway.fail_mode = mode
            self.assert_failed_and_persisted(self.create(), 502, "gateway_invalid_response")

    def test_gateway_unreachable(self):
        # Simula "conexão recusada" diretamente: o comportamento real de uma porta
        # fechada varia entre sistemas (no Windows vira timeout), o que tornava o teste frágil.
        import requests
        from unittest import mock

        session = mock.Mock(spec=requests.Session)
        session.request.side_effect = requests.ConnectionError("connection refused")
        gateway = GatewayClient(self.gateway.base_url, GATEWAY_TOKEN, 0.5, session=session)
        res = create_app(self.config, gateway=gateway).test_client().post(
            "/api/v1/payments", json={"amount": 5}, headers=AUTH)
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.get_json()["error"]["code"], "gateway_unavailable")

    def test_wrong_gateway_token_configured(self):
        cfg = Config(**{**self.config.__dict__, "gateway_token": "wrong"})
        res = create_app(cfg).test_client().post("/api/v1/payments", json={"amount": 5}, headers=AUTH)
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.get_json()["error"]["code"], "gateway_auth_error")


class TestIdempotency(ApiTestCase):
    def test_replay_returns_same_payment_without_calling_gateway_again(self):
        headers = {"Idempotency-Key": "pedido-1001-a"}
        first = self.post("/api/v1/payments", {"amount": 10}, headers)
        calls_after_first = len(self.gateway.calls)
        second = self.post("/api/v1/payments", {"amount": 10}, headers)
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers["Idempotent-Replayed"], "true")
        self.assertEqual(first.get_json(), second.get_json())
        self.assertEqual(len(self.gateway.calls), calls_after_first)
        total = self.client.get("/api/v1/payments", headers=AUTH).get_json()["pagination"]["total"]
        self.assertEqual(total, 1)

    def test_same_key_different_body_conflicts(self):
        headers = {"Idempotency-Key": "pedido-1001-a"}
        self.post("/api/v1/payments", {"amount": 10}, headers)
        res = self.post("/api/v1/payments", {"amount": 11}, headers)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.get_json()["error"]["code"], "idempotency_key_conflict")

    def test_invalid_key_rejected(self):
        res = self.post("/api/v1/payments", {"amount": 10}, {"Idempotency-Key": "short"})
        self.assertEqual(res.status_code, 422)

    def test_concurrent_requests_with_same_key_create_one_payment(self):
        import threading
        results = []

        def worker():
            res = self.app.test_client().post(
                "/api/v1/payments", json={"amount": 10},
                headers={**AUTH, "Idempotency-Key": "concorrente-0001"},
            )
            results.append((res.status_code, res.get_json().get("id")))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(results), 8)
        self.assertTrue(all(code in (200, 201) for code, _ in results), results)
        self.assertEqual(len({pid for _, pid in results}), 1)
        total = self.client.get("/api/v1/payments", headers=AUTH).get_json()["pagination"]["total"]
        self.assertEqual(total, 1)

    def test_without_key_each_request_creates_new_payment(self):
        a = self.create().get_json()["id"]
        b = self.create().get_json()["id"]
        self.assertNotEqual(a, b)


class TestLifecycle(ApiTestCase):
    def test_cancel_pending(self):
        pid = self.create().get_json()["id"]
        res = self.post(f"/api/v1/payments/{pid}/cancel", {"reason": "Cliente desistiu"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["status"], "cancelled")
        self.assertTrue(self.gateway.calls[-1]["path"].endswith("/cancel"))
        self.assertEqual(self.gateway.calls[-1]["json"], {"reason": "Cliente desistiu"})
        events = self.client.get(f"/api/v1/payments/{pid}/events", headers=AUTH).get_json()["data"]
        self.assertEqual(events[-1]["to_status"], "cancelled")
        self.assertIn("Cliente desistiu", events[-1]["detail"])

    def test_cancel_without_body(self):
        pid = self.create().get_json()["id"]
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/cancel").status_code, 200)

    def test_refund_approved(self):
        pid = self.create(simulate_status="approved").get_json()["id"]
        res = self.post(f"/api/v1/payments/{pid}/refund")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["status"], "refunded")

    def test_invalid_transitions_return_409_and_do_not_call_gateway(self):
        approved = self.create(simulate_status="approved").get_json()["id"]
        pending = self.create().get_json()["id"]
        failed = self.create(simulate_status="failed").get_json()["id"]
        cases = [(approved, "cancel"), (pending, "refund"), (failed, "cancel"), (failed, "refund")]
        for pid, action in cases:
            before = len(self.gateway.calls)
            res = self.post(f"/api/v1/payments/{pid}/{action}")
            self.assertEqual(res.status_code, 409, (pid, action))
            self.assertEqual(res.get_json()["error"]["code"], "invalid_state_transition")
            self.assertEqual(len(self.gateway.calls), before)

    def test_terminal_states_cannot_change_again(self):
        pid = self.create().get_json()["id"]
        self.post(f"/api/v1/payments/{pid}/cancel")
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/cancel").status_code, 409)
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/refund").status_code, 409)
        pid = self.create(simulate_status="approved").get_json()["id"]
        self.post(f"/api/v1/payments/{pid}/refund")
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/refund").status_code, 409)

    def test_gateway_failure_on_cancel_keeps_status(self):
        pid = self.create().get_json()["id"]
        self.gateway.fail_mode = "http500"
        res = self.post(f"/api/v1/payments/{pid}/cancel")
        self.assertEqual(res.status_code, 502)
        self.gateway.fail_mode = None
        self.assertEqual(self.client.get(f"/api/v1/payments/{pid}", headers=AUTH).get_json()["status"], "pending")

    def test_unexpected_status_from_gateway_keeps_status(self):
        pid = self.create(simulate_status="approved").get_json()["id"]
        self.gateway.fail_mode = "wrongstatus"
        res = self.post(f"/api/v1/payments/{pid}/refund")
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.get_json()["error"]["code"], "gateway_invalid_response")
        self.gateway.fail_mode = None
        self.assertEqual(self.client.get(f"/api/v1/payments/{pid}", headers=AUTH).get_json()["status"], "approved")

    def test_concurrent_change_is_detected(self):
        """Se o estado mudar entre a leitura e a escrita, a transição atômica falha."""
        from app.db import connect
        from app.repository import PaymentRepository
        pid = self.create().get_json()["id"]
        conn = connect(self.config.database_path)
        try:
            repo = PaymentRepository(conn)
            self.assertTrue(repo.transition(pid, "pending", "cancelled", "api"))
            self.assertFalse(repo.transition(pid, "pending", "approved", "api"))
        finally:
            conn.close()

    def test_unknown_payment_and_reason_validation(self):
        self.assertEqual(self.client.get("/api/v1/payments/pay_missing", headers=AUTH).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/payments/pay_missing/events", headers=AUTH).status_code, 404)
        self.assertEqual(self.post("/api/v1/payments/pay_missing/cancel").status_code, 404)
        pid = self.create().get_json()["id"]
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/cancel", {"reason": 5}).status_code, 422)
        self.assertEqual(self.post(f"/api/v1/payments/{pid}/cancel", {"other": 1}).status_code, 422)


class TestListing(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.ids = []
        for i in range(5):
            status = "approved" if i % 2 == 0 else None
            extra = {"simulate_status": status} if status else {}
            self.ids.append(self.create(reference=f"ref-{i}", **extra).get_json()["id"])

    def list(self, query=""):
        return self.client.get(f"/api/v1/payments{query}", headers=AUTH)

    def test_default_listing_newest_first(self):
        body = self.list().get_json()
        self.assertEqual(body["pagination"], {"total": 5, "limit": 20, "offset": 0})
        self.assertEqual([p["id"] for p in body["data"]], list(reversed(self.ids)))

    def test_pagination(self):
        page1 = self.list("?limit=2&offset=0").get_json()
        page2 = self.list("?limit=2&offset=2").get_json()
        page3 = self.list("?limit=2&offset=4").get_json()
        self.assertEqual([len(p["data"]) for p in (page1, page2, page3)], [2, 2, 1])
        seen = [p["id"] for page in (page1, page2, page3) for p in page["data"]]
        self.assertEqual(len(set(seen)), 5)

    def test_filters(self):
        self.assertEqual(self.list("?status=approved").get_json()["pagination"]["total"], 3)
        self.assertEqual(self.list("?status=pending").get_json()["pagination"]["total"], 2)
        self.assertEqual(self.list("?reference=ref-3").get_json()["data"][0]["id"], self.ids[3])
        self.assertEqual(self.list("?status=approved&reference=ref-1").get_json()["pagination"]["total"], 0)
        self.assertEqual(self.list("?method=pix").get_json()["pagination"]["total"], 5)

    def test_date_filters(self):
        self.assertEqual(self.list("?created_from=2000-01-01T00:00:00Z").get_json()["pagination"]["total"], 5)
        self.assertEqual(self.list("?created_to=2000-01-01").get_json()["pagination"]["total"], 0)
        self.assertEqual(self.list("?created_from=2099-01-01T00:00:00Z").get_json()["pagination"]["total"], 0)

    def test_invalid_query_params(self):
        for query in ("?status=bogus", "?limit=0", "?limit=101", "?limit=abc", "?offset=-1",
                      "?created_from=yesterday", "?created_from=2026-12-02&created_to=2026-12-01"):
            res = self.list(query)
            self.assertEqual(res.status_code, 422, query)
            self.assertEqual(res.get_json()["error"]["code"], "validation_error")


class TestDocs(ApiTestCase):
    def test_openapi_and_swagger_ui_are_public(self):
        spec = self.client.get("/openapi.json")
        self.assertEqual(spec.status_code, 200)
        self.assertEqual(spec.get_json()["openapi"], "3.0.3")
        docs = self.client.get("/docs")
        self.assertEqual(docs.status_code, 200)
        self.assertIn("swagger-ui", docs.get_data(as_text=True))
        self.assertEqual(self.client.get("/docs/init.js").status_code, 200)

    def test_every_route_is_documented_and_vice_versa(self):
        spec_ops = set()
        for path, item in self.client.get("/openapi.json").get_json()["paths"].items():
            for method in item:
                spec_ops.add((method.upper(), path))
        app_ops = set()
        for rule in self.app.url_map.iter_rules():
            if rule.rule.startswith(("/api/", "/health")):
                for method in rule.methods - {"HEAD", "OPTIONS"}:
                    app_ops.add((method, rule.rule.replace("<payment_id>", "{payment_id}")))
        self.assertEqual(spec_ops, app_ops)

    def test_all_refs_resolve_and_all_ops_have_responses_and_examples(self):
        spec = self.client.get("/openapi.json").get_json()
        text = json.dumps(spec)
        import re
        for ref in set(re.findall(r'"\$ref": "#/([^"]+)"', text)):
            node = spec
            for part in ref.split("/"):
                node = node[part]
        for path, item in spec["paths"].items():
            for method, op in item.items():
                self.assertTrue(op["responses"], (method, path))
                self.assertIn("operationId", op)
                for code, resp in op["responses"].items():
                    resolved = resp
                    if "$ref" in resp:
                        node = spec
                        for part in resp["$ref"][2:].split("/"):
                            node = node[part]
                        resolved = node
                    self.assertTrue("content" in resolved or code == "204", (method, path, code))


if __name__ == "__main__":
    unittest.main()
