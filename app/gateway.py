"""Cliente HTTP do gateway Juntos Se Faz (staging).

Isola tudo que é específico do provedor: autenticação, timeouts, tradução de
erros e validação do formato das respostas. O restante da aplicação só vê
`GatewayPayment` e `GatewayError`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import requests

from .errors import ApiError

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")


@dataclass(frozen=True)
class GatewayPayment:
    id: str
    status: str
    pix_code: str | None = None


class GatewayError(Exception):
    """Falha na comunicação com o gateway.

    kind: auth | rate_limited | timeout | unavailable | rejected | invalid_response
    """

    def __init__(self, kind: str, message: str, gateway_code: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.gateway_code = gateway_code

    def to_api_error(self, payment_id: str | None = None) -> ApiError:
        status, code, message = {
            "auth": (502, "gateway_auth_error", "O gateway recusou as credenciais configuradas."),
            "rate_limited": (503, "gateway_rate_limited", "O gateway limitou as requisições. Tente novamente."),
            "timeout": (504, "gateway_timeout", "O gateway não respondeu a tempo."),
            "unavailable": (502, "gateway_unavailable", "O gateway está indisponível."),
            "rejected": (502, "gateway_rejected", "O gateway rejeitou a operação."),
            "invalid_response": (502, "gateway_invalid_response", "Resposta inesperada do gateway."),
        }[self.kind]
        details: dict[str, Any] = {}
        if payment_id:
            details["payment_id"] = payment_id
        if self.gateway_code:
            details["gateway_error"] = self.gateway_code
        headers = {"Retry-After": "5"} if self.kind == "rate_limited" else {}
        return ApiError(status, code, message, details or None, headers)


class GatewayClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = 10.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self.session = session or requests.Session()

    def __repr__(self) -> str:  # nunca expor o token em logs/tracebacks
        return f"GatewayClient(base_url={self.base_url!r}, token='***')"

    # -- operações ---------------------------------------------------------
    def create_payment(
        self,
        *,
        amount: float,
        currency: str,
        method: str,
        reference: str | None,
        description: str | None,
        simulate_status: str | None = None,
    ) -> GatewayPayment:
        body: dict[str, Any] = {"amount": amount, "currency": currency, "method": method}
        if reference:
            body["reference"] = reference
        if description:
            body["description"] = description
        if simulate_status:
            body["status"] = simulate_status  # só tem efeito no sandbox
        data = self._request("POST", "/payments", body)
        return self._parse(data)

    def run_action(
        self, gateway_id: str, action: str, expected_status: str, reason: str | None = None
    ) -> GatewayPayment:
        """Executa cancel/refund etc. e confere o status devolvido."""
        if not _ID_RE.match(gateway_id):
            raise GatewayError("invalid_response", "identificador do gateway inválido")
        body = {"reason": reason} if reason else None
        data = self._request("POST", f"/payments/{gateway_id}/{action}", body)
        result = self._parse(data)
        if result.status != expected_status:
            raise GatewayError(
                "invalid_response",
                f"status inesperado após {action}: {result.status!r}",
            )
        return result

    # -- infraestrutura ----------------------------------------------------
    def _request(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        try:
            response = self.session.request(
                method,
                f"{self.base_url}{path}",
                json=body if body is not None else {},
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/json",
                },
                timeout=self.timeout,
            )
        except requests.Timeout as exc:
            raise GatewayError("timeout", "timeout ao chamar o gateway") from exc
        except requests.RequestException as exc:
            raise GatewayError("unavailable", "falha de rede ao chamar o gateway") from exc

        gateway_code = self._error_code(response)
        if response.status_code == 401:
            raise GatewayError("auth", "token recusado", gateway_code)
        if response.status_code == 429:
            raise GatewayError("rate_limited", "limite de requisições excedido", gateway_code)
        if response.status_code >= 500:
            raise GatewayError("unavailable", f"gateway respondeu {response.status_code}", gateway_code)
        if response.status_code >= 400:
            raise GatewayError("rejected", f"gateway respondeu {response.status_code}", gateway_code)

        try:
            data = response.json()
        except ValueError as exc:
            raise GatewayError("invalid_response", "corpo não é JSON") from exc
        if not isinstance(data, dict):
            raise GatewayError("invalid_response", "corpo não é um objeto JSON")
        return data

    @staticmethod
    def _error_code(response: requests.Response) -> str | None:
        if response.status_code < 400:
            return None
        try:
            code = response.json().get("error")
        except (ValueError, AttributeError):
            return None
        return code if isinstance(code, str) and _CODE_RE.match(code) else None

    @staticmethod
    def _parse(data: dict[str, Any]) -> GatewayPayment:
        gateway_id, status = data.get("id"), data.get("status")
        if not isinstance(gateway_id, str) or not _ID_RE.match(gateway_id):
            raise GatewayError("invalid_response", "resposta sem 'id' válido")
        if not isinstance(status, str) or not status:
            raise GatewayError("invalid_response", "resposta sem 'status'")
        pix_code = data.get("pix_code")
        return GatewayPayment(
            id=gateway_id,
            status=status,
            pix_code=pix_code if isinstance(pix_code, str) else None,
        )
