"""Especificação OpenAPI 3.0 da API (servida em /openapi.json e usada pelo Swagger UI)."""
from __future__ import annotations

from typing import Any

from .validation import PAYMENT_STATUSES, SIMULATABLE_STATUSES, SUPPORTED_CURRENCIES, SUPPORTED_METHODS

PAYMENT_EXAMPLE = {
    "id": "pay_3f2b1c9e4d5a4e7f8a9b0c1d2e3f4a5b",
    "status": "pending",
    "amount": 39.9,
    "currency": "BRL",
    "method": "pix",
    "description": "E-book de Python",
    "reference": "pedido-1001",
    "customer_name": "Maria Silva",
    "customer_email": "maria@example.com",
    "pix_code": "SIMULATED_PIX_NOT_PAYABLE_payments_0123456789abcdef",
    "failure_reason": None,
    "gateway": {"id": "payments_0123456789abcdef", "status": "pending"},
    "created_at": "2026-12-03T12:00:00.000Z",
    "updated_at": "2026-12-03T12:00:00.000Z",
}


def _error_response(description: str, code: str, message: str, details: Any = None) -> dict[str, Any]:
    example: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        example["error"]["details"] = details
    return {
        "description": description,
        "content": {"application/json": {
            "schema": {"$ref": "#/components/schemas/Error"},
            "example": example,
        }},
    }


_RESPONSES = {
    "Unauthorized": _error_response("Chave de API ausente ou inválida.", "unauthorized", "Chave de API ausente ou inválida."),
    "NotFound": _error_response("Pagamento não encontrado.", "payment_not_found", "Pagamento não encontrado."),
    "ValidationError": _error_response(
        "Dados inválidos.", "validation_error", "Dados inválidos.",
        [{"field": "amount", "message": "deve ser maior que zero"}],
    ),
    "InvalidTransition": _error_response(
        "O estado atual do pagamento não permite a operação, ou a Idempotency-Key conflita.",
        "invalid_state_transition",
        "Não é possível executar 'cancel' em um pagamento com status 'approved'.",
        {"current_status": "approved", "required_status": "pending"},
    ),
    "GatewayError": _error_response(
        "Falha ao comunicar com o gateway (502/503/504). Se o pagamento já havia sido registrado, o id vem em details.payment_id.",
        "gateway_unavailable", "O gateway está indisponível.", {"payment_id": "pay_3f2b1c9e4d5a4e7f8a9b0c1d2e3f4a5b"},
    ),
}

_PAYMENT_ID_PARAM = {
    "name": "payment_id", "in": "path", "required": True,
    "description": "Identificador do pagamento (prefixo `pay_`).",
    "schema": {"type": "string"}, "example": PAYMENT_EXAMPLE["id"],
}

_REASON_BODY = {
    "required": False,
    "content": {"application/json": {
        "schema": {"$ref": "#/components/schemas/ActionRequest"},
        "example": {"reason": "Cliente desistiu da compra"},
    }},
}


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/responses/{name}"}


def build_spec() -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Payments API",
            "version": "1.0.0",
            "description": (
                "API de pagamentos Pix integrada ao **gateway Juntos Se Faz (staging)**.\n\n"
                "- Autenticação: `Authorization: Bearer <API_KEY>` (use o botão **Authorize**).\n"
                "- Criação idempotente: envie `Idempotency-Key` para repetir a requisição com segurança.\n"
                "- Estados: `pending → approved | declined | failed | cancelled | expired` e `approved → refunded`.\n"
                "- O sandbox é simulado: nenhum dinheiro é movimentado e o `pix_code` não é pagável.\n"
                "- Todos os erros seguem o formato `{\"error\": {\"code\", \"message\", \"details\"}}`."
            ),
        },
        "servers": [{"url": "/", "description": "Servidor atual"}],
        "tags": [
            {"name": "Payments", "description": "Criação, consulta e ciclo de vida dos pagamentos."},
            {"name": "Health", "description": "Verificação de disponibilidade."},
        ],
        "paths": {
            "/api/v1/payments": {
                "post": {
                    "tags": ["Payments"], "operationId": "createPayment",
                    "summary": "Cria um pagamento",
                    "description": "Registra o pagamento localmente, cria a cobrança no gateway e devolve o estado resultante.",
                    "security": [{"bearerAuth": []}],
                    "parameters": [{
                        "name": "Idempotency-Key", "in": "header", "required": False,
                        "description": "Chave única (8–64 caracteres) para repetir a criação sem duplicar. Repetir a chave com o mesmo corpo devolve o pagamento original (200 + `Idempotent-Replayed: true`); com corpo diferente, 409.",
                        "schema": {"type": "string", "minLength": 8, "maxLength": 64}, "example": "pedido-1001-tentativa-1",
                    }],
                    "requestBody": {"required": True, "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/CreatePaymentRequest"},
                        "examples": {
                            "pix": {"summary": "Pix simples", "value": {
                                "amount": 39.9, "currency": "BRL", "method": "pix",
                                "description": "E-book de Python", "reference": "pedido-1001",
                                "customer_name": "Maria Silva", "customer_email": "maria@example.com"}},
                            "aprovado": {"summary": "Forçar aprovação (sandbox)", "value": {
                                "amount": 10, "simulate_status": "approved"}},
                        },
                    }}},
                    "responses": {
                        "201": {
                            "description": "Pagamento criado.",
                            "headers": {"Location": {"description": "URL do recurso criado.", "schema": {"type": "string"}}},
                            "content": {"application/json": {
                                "schema": {"$ref": "#/components/schemas/Payment"}, "example": PAYMENT_EXAMPLE}},
                        },
                        "200": {
                            "description": "Repetição idempotente: devolve o pagamento já criado.",
                            "headers": {"Idempotent-Replayed": {"schema": {"type": "string", "example": "true"}}},
                            "content": {"application/json": {
                                "schema": {"$ref": "#/components/schemas/Payment"}, "example": PAYMENT_EXAMPLE}},
                        },
                        "400": _error_response("JSON malformado.", "invalid_json", "O corpo da requisição não é um JSON válido."),
                        "401": _ref("Unauthorized"),
                        "409": _error_response("Idempotency-Key reutilizada com corpo diferente.", "idempotency_key_conflict",
                                               "Esta Idempotency-Key já foi usada com um corpo de requisição diferente."),
                        "413": _error_response("Corpo maior que 16 KB.", "payload_too_large", "O corpo da requisição excede o limite permitido."),
                        "415": _error_response("Content-Type diferente de application/json.", "unsupported_media_type",
                                               "Envie o corpo com Content-Type: application/json."),
                        "422": _ref("ValidationError"),
                        "502": _ref("GatewayError"),
                        "503": _error_response("Gateway limitou as requisições (inclui `Retry-After`).", "gateway_rate_limited",
                                               "O gateway limitou as requisições. Tente novamente."),
                        "504": _error_response("Gateway não respondeu dentro do timeout.", "gateway_timeout", "O gateway não respondeu a tempo."),
                    },
                },
                "get": {
                    "tags": ["Payments"], "operationId": "listPayments",
                    "summary": "Lista pagamentos (histórico com filtros)",
                    "description": "Ordenado do mais recente para o mais antigo.",
                    "security": [{"bearerAuth": []}],
                    "parameters": [
                        {"name": "status", "in": "query", "schema": {"type": "string", "enum": list(PAYMENT_STATUSES)}},
                        {"name": "method", "in": "query", "schema": {"type": "string", "enum": list(SUPPORTED_METHODS)}},
                        {"name": "reference", "in": "query", "schema": {"type": "string", "maxLength": 64}, "example": "pedido-1001"},
                        {"name": "created_from", "in": "query", "description": "Início do intervalo (ISO 8601, inclusivo).",
                         "schema": {"type": "string", "format": "date-time"}, "example": "2026-12-01T00:00:00Z"},
                        {"name": "created_to", "in": "query", "description": "Fim do intervalo (ISO 8601, inclusivo).",
                         "schema": {"type": "string", "format": "date-time"}, "example": "2026-12-31T23:59:59Z"},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}},
                        {"name": "offset", "in": "query", "schema": {"type": "integer", "minimum": 0, "default": 0}},
                    ],
                    "responses": {
                        "200": {"description": "Página de pagamentos.", "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/PaymentList"},
                            "example": {"data": [PAYMENT_EXAMPLE], "pagination": {"total": 1, "limit": 20, "offset": 0}}}}},
                        "401": _ref("Unauthorized"),
                        "422": _ref("ValidationError"),
                    },
                },
            },
            "/api/v1/payments/{payment_id}": {
                "get": {
                    "tags": ["Payments"], "operationId": "getPayment", "summary": "Consulta um pagamento",
                    "security": [{"bearerAuth": []}], "parameters": [_PAYMENT_ID_PARAM],
                    "responses": {
                        "200": {"description": "Pagamento.", "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/Payment"}, "example": PAYMENT_EXAMPLE}}},
                        "401": _ref("Unauthorized"), "404": _ref("NotFound"),
                    },
                },
            },
            "/api/v1/payments/{payment_id}/events": {
                "get": {
                    "tags": ["Payments"], "operationId": "listPaymentEvents",
                    "summary": "Histórico de mudanças de estado do pagamento",
                    "security": [{"bearerAuth": []}], "parameters": [_PAYMENT_ID_PARAM],
                    "responses": {
                        "200": {"description": "Eventos em ordem cronológica.", "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/EventList"},
                            "example": {"data": [
                                {"from_status": None, "to_status": "pending", "source": "api",
                                 "detail": "payment created", "created_at": "2026-12-03T12:00:00.000Z"},
                                {"from_status": "pending", "to_status": "cancelled", "source": "api",
                                 "detail": "cancel requested: Cliente desistiu", "created_at": "2026-12-03T12:05:00.000Z"}]}}}},
                        "401": _ref("Unauthorized"), "404": _ref("NotFound"),
                    },
                },
            },
            "/api/v1/payments/{payment_id}/cancel": {
                "post": {
                    "tags": ["Payments"], "operationId": "cancelPayment",
                    "summary": "Cancela um pagamento pendente",
                    "description": "Somente pagamentos `pending`. Cancela no gateway e então atualiza o estado local.",
                    "security": [{"bearerAuth": []}], "parameters": [_PAYMENT_ID_PARAM], "requestBody": _REASON_BODY,
                    "responses": {
                        "200": {"description": "Pagamento cancelado.", "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/Payment"}, "example": {**PAYMENT_EXAMPLE, "status": "cancelled"}}}},
                        "401": _ref("Unauthorized"), "404": _ref("NotFound"), "409": _ref("InvalidTransition"),
                        "422": _ref("ValidationError"), "502": _ref("GatewayError"),
                    },
                },
            },
            "/api/v1/payments/{payment_id}/refund": {
                "post": {
                    "tags": ["Payments"], "operationId": "refundPayment",
                    "summary": "Estorna um pagamento aprovado",
                    "description": "Somente pagamentos `approved`. Estorna no gateway e então atualiza o estado local.",
                    "security": [{"bearerAuth": []}], "parameters": [_PAYMENT_ID_PARAM], "requestBody": _REASON_BODY,
                    "responses": {
                        "200": {"description": "Pagamento estornado.", "content": {"application/json": {
                            "schema": {"$ref": "#/components/schemas/Payment"}, "example": {**PAYMENT_EXAMPLE, "status": "refunded"}}}},
                        "401": _ref("Unauthorized"), "404": _ref("NotFound"), "409": _ref("InvalidTransition"),
                        "422": _ref("ValidationError"), "502": _ref("GatewayError"),
                    },
                },
            },
            "/health": {
                "get": {
                    "tags": ["Health"], "operationId": "health", "summary": "Verifica se a API está no ar", "security": [],
                    "responses": {"200": {"description": "OK.", "content": {"application/json": {
                        "schema": {"type": "object", "properties": {"status": {"type": "string"}}},
                        "example": {"status": "ok"}}}}},
                },
            },
        },
        "components": {
            "securitySchemes": {"bearerAuth": {
                "type": "http", "scheme": "bearer",
                "description": "Valor da variável de ambiente `API_KEY` do servidor.",
            }},
            "responses": _RESPONSES,
            "schemas": {
                "CreatePaymentRequest": {
                    "type": "object", "required": ["amount"], "additionalProperties": False,
                    "properties": {
                        "amount": {"type": "number", "format": "double", "exclusiveMinimum": True, "minimum": 0,
                                   "maximum": 1000000, "multipleOf": 0.01, "example": 39.9,
                                   "description": "Valor em reais, até 2 casas decimais."},
                        "currency": {"type": "string", "enum": list(SUPPORTED_CURRENCIES), "default": "BRL"},
                        "method": {"type": "string", "enum": list(SUPPORTED_METHODS), "default": "pix"},
                        "description": {"type": "string", "maxLength": 200},
                        "reference": {"type": "string", "maxLength": 64, "pattern": "^[A-Za-z0-9._:-]{1,64}$",
                                      "description": "Referência do pedido no sistema do cliente."},
                        "customer_name": {"type": "string", "maxLength": 100},
                        "customer_email": {"type": "string", "format": "email", "maxLength": 254},
                        "simulate_status": {"type": "string", "enum": list(SIMULATABLE_STATUSES),
                                            "description": "**Somente sandbox**: força o status devolvido pelo gateway."},
                    },
                },
                "ActionRequest": {
                    "type": "object", "additionalProperties": False,
                    "properties": {"reason": {"type": "string", "maxLength": 200}},
                },
                "Payment": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "status": {"type": "string", "enum": list(PAYMENT_STATUSES)},
                        "amount": {"type": "number", "format": "double"},
                        "currency": {"type": "string"},
                        "method": {"type": "string"},
                        "description": {"type": "string", "nullable": True},
                        "reference": {"type": "string", "nullable": True},
                        "customer_name": {"type": "string", "nullable": True},
                        "customer_email": {"type": "string", "nullable": True},
                        "pix_code": {"type": "string", "nullable": True,
                                     "description": "Código Pix (no sandbox não é pagável)."},
                        "failure_reason": {"type": "string", "nullable": True,
                                           "description": "Preenchido quando a criação falhou por erro de integração."},
                        "gateway": {"type": "object", "properties": {
                            "id": {"type": "string", "nullable": True},
                            "status": {"type": "string", "nullable": True}}},
                        "created_at": {"type": "string", "format": "date-time"},
                        "updated_at": {"type": "string", "format": "date-time"},
                    },
                },
                "PaymentList": {
                    "type": "object",
                    "properties": {
                        "data": {"type": "array", "items": {"$ref": "#/components/schemas/Payment"}},
                        "pagination": {"type": "object", "properties": {
                            "total": {"type": "integer"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}},
                    },
                },
                "Event": {
                    "type": "object",
                    "properties": {
                        "from_status": {"type": "string", "nullable": True},
                        "to_status": {"type": "string"},
                        "source": {"type": "string", "enum": ["api", "gateway"]},
                        "detail": {"type": "string", "nullable": True},
                        "created_at": {"type": "string", "format": "date-time"},
                    },
                },
                "EventList": {"type": "object", "properties": {"data": {"type": "array", "items": {"$ref": "#/components/schemas/Event"}}}},
                "Error": {
                    "type": "object", "required": ["error"],
                    "properties": {"error": {"type": "object", "required": ["code", "message"], "properties": {
                        "code": {"type": "string"}, "message": {"type": "string"}, "details": {}}}},
                },
            },
        },
    }
