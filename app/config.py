"""Configuração da aplicação, lida exclusivamente de variáveis de ambiente."""
from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """Configuração obrigatória ausente ou inválida."""


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_float(name: str, value: str | None, default: float) -> float:
    if value is None or value.strip() == "":
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} deve ser um número") from exc
    if parsed <= 0:
        raise ConfigError(f"{name} deve ser maior que zero")
    return parsed


@dataclass(frozen=True)
class Config:
    api_key: str
    gateway_base_url: str
    gateway_token: str
    gateway_timeout: float = 10.0
    database_path: str = "data/payments.db"
    sandbox_simulation: bool = True
    log_level: str = "INFO"
    max_body_bytes: int = 16 * 1024

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ
        return cls(
            api_key=env.get("API_KEY", "").strip(),
            gateway_base_url=env.get(
                "GATEWAY_BASE_URL", "https://www.juntosefaz.com.br/gateway/api/v1"
            ).strip(),
            gateway_token=env.get("GATEWAY_TOKEN", "").strip(),
            gateway_timeout=_as_float(
                "GATEWAY_TIMEOUT_SECONDS", env.get("GATEWAY_TIMEOUT_SECONDS"), 10.0
            ),
            database_path=env.get("DATABASE_PATH", "data/payments.db").strip(),
            sandbox_simulation=_as_bool(env.get("SANDBOX_SIMULATION_ENABLED"), True),
            log_level=env.get("LOG_LEVEL", "INFO").strip().upper(),
        )

    def validate(self) -> None:
        missing = [
            name
            for name, value in (
                ("API_KEY", self.api_key),
                ("GATEWAY_TOKEN", self.gateway_token),
                ("GATEWAY_BASE_URL", self.gateway_base_url),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                "Variáveis de ambiente obrigatórias ausentes: " + ", ".join(missing)
            )
        if len(self.api_key) < 16:
            raise ConfigError("API_KEY deve ter pelo menos 16 caracteres")
