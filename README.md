# Payments API

API HTTP para criar e consultar transações de pagamento **Pix**, integrada ao gateway
**Juntos Se Faz (ambiente staging)**. Desenvolvida como desafio técnico de Desenvolvedor
Back-end Júnior.

**Ideia do projeto:** o back-end de uma loja de produtos digitais. O sistema da loja chama esta
API para cobrar um pedido; a API registra a transação, cria a cobrança no gateway, controla o
ciclo de vida (cancelamento, estorno) e mantém o histórico de cada mudança de estado.

## Tecnologias e arquitetura

| Item | Escolha | Motivo |
|---|---|---|
| Linguagem / framework | Python 3.12 + Flask | Simples, explícito e fácil de explicar |
| Banco | SQLite | Zero configuração; o schema é portável para PostgreSQL |
| HTTP para o gateway | `requests` | Timeouts e tratamento de erro claros |
| Documentação | OpenAPI 3.0 escrito à mão + Swagger UI | Contrato fiel ao que a API realmente faz |
| Testes | `unittest` + gateway falso local | Sem dependências extras, roda offline |
| Servidor | gunicorn (Docker) | Padrão para produção em Python |

```
app/
├── __init__.py      # fábrica da app: rotas públicas, headers, logs, tratamento de erros
├── config.py        # variáveis de ambiente (falha ao iniciar se faltar segredo)
├── routes.py        # camada HTTP fina: valida, delega, serializa
├── validation.py    # validação/normalização de entrada
├── service.py       # regras de negócio + máquina de estados
├── gateway.py       # cliente do Juntos Se Faz (único lugar que conhece o provedor)
├── repository.py    # SQL parametrizado, transições atômicas, histórico
├── db.py            # conexão e schema
├── auth.py          # Bearer token com comparação em tempo constante
├── openapi.py       # especificação OpenAPI
├── errors.py        # formato único de erro
└── logging_utils.py # logs JSON estruturados
tests/               # 51 testes + gateway falso (fake_gateway.py)
```

## Integração de pagamentos escolhida: **Juntos Se Faz** (staging)

Base: `https://www.juntosefaz.com.br/gateway/api/v1` · Auth: `Authorization: Bearer <token>`.

### Fluxo

```
Cliente ──POST /api/v1/payments──▶ API
   1. valida o corpo (422 se inválido, nada é enviado ao gateway)
   2. grava o pagamento como `pending` + evento "payment created"
   3. POST /payments no gateway  (amount, currency, method, reference, description)
   4a. sucesso  → grava gateway_id, pix_code e o status devolvido (pending/approved/declined/failed)
   4b. falha    → marca `failed` (failure_reason = código do erro) e responde 502/503/504
                  com o `payment_id` em details, para o cliente poder investigar
```

Cancelamento/estorno: a API valida o estado **antes**, chama `POST /payments/:id/cancel|refund`
no gateway, confere o status devolvido e só então atualiza o banco com uma transição atômica
(`UPDATE ... WHERE status = <esperado>`). Se o gateway falhar, o estado local **não muda**.

### Estados

```
pending ──▶ approved ──▶ refunded
   ├──────▶ declined
   ├──────▶ failed
   ├──────▶ cancelled
   └──────▶ expired
```

Transições inválidas retornam `409 invalid_state_transition` sem chamar o gateway.

### Tratamento de erros da integração

| Situação no gateway | Resposta da API |
|---|---|
| Timeout | `504 gateway_timeout` |
| 5xx / rede indisponível | `502 gateway_unavailable` |
| 401 (token inválido) | `502 gateway_auth_error` (nunca devolve o token) |
| 429 | `503 gateway_rate_limited` + `Retry-After` |
| 4xx inesperado | `502 gateway_rejected` |
| JSON inválido / sem `id`/`status` / status inesperado | `502 gateway_invalid_response` |

### Particularidades do sandbox (documentadas pelo próprio gateway)

- As operações são **simuladas e sem persistência**: `GET /payments/:id` do gateway devolve um
  registro demonstrativo e não reflete o que foi criado. Por isso a API trata o **banco local
  como fonte da verdade** e **não** faz "sync" a partir do gateway (isso sobrescreveria o estado
  com dados falsos).
- O gateway aceita `status` na criação (`approved`, `declined`, `failed`). A API expõe isso como
  `simulate_status`, **apenas para testes**; desative com `SANDBOX_SIMULATION_ENABLED=false`.
- O `pix_code` retornado não é pagável.
- Webhooks: a documentação do sandbox não descreve entrega de webhooks, então não foram
  implementados (seria o próximo passo ao migrar para produção).

## Endpoints

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/api/v1/payments` | Cria pagamento (suporta `Idempotency-Key`) |
| `GET` | `/api/v1/payments` | Lista com filtros `status`, `method`, `reference`, `created_from`, `created_to` e paginação `limit`/`offset` |
| `GET` | `/api/v1/payments/{id}` | Consulta um pagamento |
| `GET` | `/api/v1/payments/{id}/events` | Histórico de mudanças de estado |
| `POST` | `/api/v1/payments/{id}/cancel` | Cancela um pagamento `pending` |
| `POST` | `/api/v1/payments/{id}/refund` | Estorna um pagamento `approved` |
| `GET` | `/health` | Verificação de disponibilidade (pública) |
| `GET` | `/docs` · `/openapi.json` | Swagger UI e especificação (públicas) |

Todos os erros seguem `{"error": {"code", "message", "details"}}`. Códigos HTTP usados:
`200, 201, 400, 401, 404, 405, 409, 413, 415, 422, 502, 503, 504`.

## Como executar

### Pré-requisitos
Python 3.12+ e um token de staging do gateway: crie uma conta em
<https://www.juntosefaz.com.br/gateway/conta>.

### Local

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edite .env: defina API_KEY (gere com o comando abaixo) e GATEWAY_TOKEN
python -c "import secrets; print(secrets.token_urlsafe(32))"

python wsgi.py        # http://localhost:8000
```

O banco SQLite e as tabelas são criados automaticamente em `DATABASE_PATH` na primeira execução
(não há migração manual). A aplicação **não inicia** se `API_KEY` ou `GATEWAY_TOKEN` estiverem
ausentes.

### Docker

```bash
cp .env.example .env     # preencha API_KEY e GATEWAY_TOKEN
docker compose up --build
```

### Variáveis de ambiente (`.env.example`)

| Variável | Descrição | Padrão |
|---|---|---|
| `API_KEY` | Chave exigida dos clientes desta API (mín. 16 caracteres) | — (obrigatória) |
| `GATEWAY_TOKEN` | Token de staging do Juntos Se Faz | — (obrigatória) |
| `GATEWAY_BASE_URL` | URL base do gateway | `https://www.juntosefaz.com.br/gateway/api/v1` |
| `GATEWAY_TIMEOUT_SECONDS` | Timeout das chamadas ao gateway | `10` |
| `DATABASE_PATH` | Arquivo SQLite | `data/payments.db` |
| `SANDBOX_SIMULATION_ENABLED` | Habilita `simulate_status` | `true` |
| `LOG_LEVEL` | Nível de log | `INFO` |
| `PORT` | Porta (execução local) | `8000` |

## Swagger UI

Com a API rodando: **<http://localhost:8000/docs>** (especificação em `/openapi.json`).

1. Clique em **Authorize** e informe o valor de `API_KEY` (sem o prefixo `Bearer`).
2. Abra `POST /api/v1/payments` → **Try it out** → **Execute**.
3. Copie o `id` retornado e use nos demais endpoints.

> O Swagger UI carrega seus assets do CDN jsDelivr (versão fixada), então o navegador precisa
> de acesso à internet. A API em si não depende do CDN.

Exemplo com cURL:

```bash
curl -X POST http://localhost:8000/api/v1/payments \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: pedido-1001-tentativa-1" \
  -d '{"amount": 39.90, "reference": "pedido-1001", "description": "E-book de Python"}'

curl -X POST http://localhost:8000/api/v1/payments/<id>/cancel \
  -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
  -d '{"reason": "Cliente desistiu"}'
```

## Testes

```bash
python -m unittest discover -s tests -t . -v
```

51 testes, sem rede: sobem um **gateway falso** local (`tests/fake_gateway.py`) que reproduz o
contrato documentado do Juntos Se Faz e permite injetar falhas (timeout, 401, 429, 5xx, JSON
inválido, status inesperado). Cobrem validação, autenticação, integração e erros, idempotência
(inclusive concorrente), máquina de estados, listagem/filtros e consistência da especificação
OpenAPI com as rotas reais.

## Decisões de segurança e qualidade

- Segredos somente por variável de ambiente; `.env` no `.gitignore`; `repr` do cliente do
  gateway oculta o token; testes verificam que o token não aparece nas respostas de erro.
- Autenticação Bearer com `hmac.compare_digest`; falha se o servidor subir sem chaves.
- SQL sempre parametrizado (nomes de coluna dinâmicos vêm de uma allowlist).
- Validação estrita: campos desconhecidos são rejeitados; valores monetários são lidos como
  `Decimal` (sem `float`), com até 2 casas, > 0, ≤ 1.000.000; `NaN`/`Infinity` rejeitados;
  valores guardados em centavos (inteiro).
- Limite de corpo de 16 KB; `Content-Type` obrigatório; `X-Request-Id` saneado.
- Idempotência por `Idempotency-Key` com `UNIQUE` no banco (resolve requisições concorrentes) e
  impressão digital do corpo (mesma chave + corpo diferente → 409).
- Transições de estado atômicas (compare-and-swap) e histórico em `payment_events`.
- Logs JSON com `request_id`, método, rota, status e duração — sem corpos nem credenciais.
- Headers: `X-Content-Type-Options`, `Cache-Control: no-store`, CSP restritiva.
- Container roda como usuário sem privilégios.

### Limitações conhecidas (escopo do desafio)

- SQLite com 1 worker: suficiente para o desafio; em produção, PostgreSQL + migrações (Alembic).
- Sem rate limiting próprio e sem retentativas automáticas em `POST` ao gateway (evita cobrança
  duplicada; a `Idempotency-Key` permite ao cliente repetir com segurança).
- Se o processo cair entre gravar `pending` e receber a resposta do gateway, o pagamento fica
  `pending` sem `gateway_id`; um job de reconciliação resolveria isso em produção.

## Uso de inteligência artificial

**Ferramenta:** Claude (Anthropic), em conversa de chat.

**Em quais etapas e para quê**

- Leitura do enunciado e da documentação do gateway e definição do escopo.
- Geração do código da API (todas as camadas descritas acima), do gateway falso, dos testes, da
  especificação OpenAPI, do Dockerfile e deste README.

**Como o código foi validado**

- A suíte de 51 testes foi executada e passa; um teste ponta a ponta subiu o servidor HTTP real
  contra o gateway falso (criar, repetir com idempotência, consultar, cancelar, 409, 401, `/docs`).
- Os testes detectaram um bug durante o desenvolvimento (corpo da requisição lido duas vezes em
  `cancel`/`refund`), que foi corrigido.
- Os logs foram inspecionados para confirmar que não vazam token nem chave de API.

**O que NÃO foi validado:** chamadas contra o gateway **real** (exigem o token pessoal de
staging) e a execução do Docker/Compose. Ambos devem ser conferidos pelo autor antes da entrega.

<!-- AUTOR: revise e ajuste esta seção para refletir exatamente o que VOCÊ revisou, executou e
     entendeu, incluindo a execução real contra o gateway, antes de enviar. -->
