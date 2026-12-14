# ocpp-central-system

[![CI](https://github.com/VincenzoGranata/ocpp-central-system/actions/workflows/ci.yml/badge.svg)](https://github.com/VincenzoGranata/ocpp-central-system/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue.svg)](https://www.python.org/)

A lightweight **OCPP 1.6-J Central System** (CSMS) written in modern, typed Python on top of
`asyncio` and [`websockets`](https://websockets.readthedocs.io/). It speaks the JSON flavour of
the Open Charge Point Protocol to EV chargers, keeps track of connectors and charging sessions,
and exposes a small REST API to inspect state and send remote commands.

The OCPP-J framing is implemented from scratch in a single small module, so the code doubles as
a readable reference for how the protocol works on the wire.

## Features

- WebSocket endpoint `ws://<host>:9000/ocpp/{chargePointId}` with `ocpp1.6` subprotocol negotiation
- Hand-written OCPP-J framing: `CALL`, `CALLRESULT`, `CALLERROR` with spec error codes
- Charge-point-initiated operations: `BootNotification`, `Heartbeat`, `StatusNotification`,
  `Authorize`, `StartTransaction`, `StopTransaction`, `MeterValues`
- Central-system-initiated commands: `RemoteStartTransaction`, `RemoteStopTransaction`, with
  request/response correlation through futures and a configurable timeout
- In-memory repository for charge points, connectors and transactions, with energy (Wh)
  computed from meter values (`Wh` and `kWh` registers supported)
- `idTag` allowlist, `ConcurrentTx` detection per connector
- REST/JSON admin API (aiohttp)
- Charge point simulator for demos and end-to-end tests
- Two runtime dependencies, fully typed, linted with Ruff, 40+ tests

## Architecture

```mermaid
flowchart LR
    CP1[Charge point] -- "OCPP 1.6-J<br/>WebSocket" --> WS
    CP2[Simulator] -- "OCPP 1.6-J<br/>WebSocket" --> WS
    Admin[Operator / scripts] -- "REST / JSON" --> API

    subgraph CSMS["ocpp-central-system"]
        WS[CentralSystem<br/>websockets server] --> S[ChargePointSession<br/>one per connection]
        S -- "parse / serialize" --> F[framing]
        S -- "CALL" --> D[Dispatcher]
        D --> H[Handlers]
        H --> R[(Repository<br/>in-memory)]
        API[Admin API<br/>aiohttp] --> R
        API -- "remote_start / remote_stop" --> WS
    end
```

| Module | Responsibility |
| --- | --- |
| `framing.py` | Encode/decode OCPP-J frames, error codes, `OCPPError` |
| `dispatcher.py` | Action registry (command pattern) turning a `Call` into `CallResult`/`CallError` |
| `handlers.py` | One coroutine per OCPP action, pure functions of context + payload |
| `session.py` | Per-connection receive loop and outbound calls correlated by `uniqueId` |
| `central_system.py` | WebSocket server, path/subprotocol checks, session registry, remote commands |
| `repository.py` | Storage port (`Repository` protocol) and an in-memory adapter |
| `api.py` | REST admin API |

Handlers depend only on the `Repository` protocol, so a database-backed adapter can be dropped in
without touching protocol code.

## Charging session

```mermaid
sequenceDiagram
    autonumber
    participant CP as Charge point
    participant CS as Central system
    participant Op as Operator (REST)

    CP->>CS: BootNotification
    CS-->>CP: Accepted, interval=300
    CP->>CS: StatusNotification (Available)
    Op->>CS: POST /remote-start {idTag}
    CS->>CP: RemoteStartTransaction
    CP-->>CS: Accepted
    CS-->>Op: 200 {"status": "Accepted"}
    CP->>CS: StatusNotification (Preparing)
    CP->>CS: StartTransaction {idTag, meterStart}
    CS-->>CP: transactionId, idTagInfo=Accepted
    CP->>CS: StatusNotification (Charging)
    loop every sample interval
        CP->>CS: MeterValues (Energy.Active.Import.Register)
        CS-->>CP: {}
    end
    Op->>CS: POST /remote-stop {transactionId}
    CS->>CP: RemoteStopTransaction
    CP-->>CS: Accepted
    CP->>CS: StopTransaction {meterStop, reason=Remote}
    CS-->>CP: {}
    CP->>CS: StatusNotification (Available)
```

## Quickstart

### Local

Requires Python 3.11+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Terminal 1: central system, accepting two idTags
ocpp-csms --id-tags DEMO1,DEMO2

# Terminal 2: run a scripted charging session
python -m simulator.charge_point --id CP-001 --id-tag DEMO1

# Inspect the result
curl -s localhost:8080/api/transactions
```

To drive the charger remotely instead, start the simulator with `--wait-remote` and use the API:

```bash
python -m simulator.charge_point --id CP-001 --wait-remote
curl -s -X POST localhost:8080/api/charge-points/CP-001/remote-start \
     -H 'Content-Type: application/json' -d '{"idTag": "DEMO1", "connectorId": 1}'
```

### Docker

```bash
docker compose up --build                    # central system only
docker compose --profile demo up --build     # plus a simulated charge point
```

### Configuration

| Flag | Env variable | Default |
| --- | --- | --- |
| `--host` | `CSMS_HOST` | `0.0.0.0` |
| `--ocpp-port` | `CSMS_OCPP_PORT` | `9000` |
| `--api-port` | `CSMS_API_PORT` | `8080` |
| `--id-tags` | `CSMS_ID_TAGS` | empty (all tags rejected) |
| `--call-timeout` | `CSMS_CALL_TIMEOUT` | `30` seconds |
| `--log-level` | `CSMS_LOG_LEVEL` | `INFO` |

## Admin API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Liveness probe |
| `GET` | `/api/charge-points` | All known charge points with connector status |
| `GET` | `/api/charge-points/{id}` | Single charge point |
| `GET` | `/api/transactions?chargePointId=&active=true` | Transactions with delivered energy (Wh) |
| `POST` | `/api/charge-points/{id}/remote-start` | Body `{"idTag": "...", "connectorId": 1}` |
| `POST` | `/api/charge-points/{id}/remote-stop` | Body `{"transactionId": 1}` |

Remote commands return `{"status": "Accepted" | "Rejected"}`; `409` if the charge point is
offline, `504` if it does not answer within the call timeout, `502` on a `CALLERROR`.

## Project structure

```
ocpp-central-system/
├── src/ocpp_csms/
│   ├── __main__.py         # CLI entry point (ocpp-csms)
│   ├── api.py              # REST admin API
│   ├── central_system.py   # WebSocket server and remote commands
│   ├── dispatcher.py       # Action registry
│   ├── framing.py          # OCPP-J message framing
│   ├── handlers.py         # OCPP 1.6 operation handlers
│   ├── models.py           # Domain dataclasses and enums
│   ├── repository.py       # Repository protocol + in-memory adapter
│   └── session.py          # Per-connection message loop
├── simulator/
│   └── charge_point.py     # Scripted charge point
├── tests/                  # Unit and integration tests
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

## Testing

```bash
pytest            # unit + integration tests
ruff check .      # lint
ruff format --check .
```

The integration suite starts the WebSocket server on an ephemeral port, connects the simulator
and exercises the admin API in the same event loop: a scripted session, remote start/stop
round trips and handshake rejection cases.

## Roadmap

- [ ] JSON schema validation of payloads against the official OCPP 1.6 schemas
- [ ] Persistent repository adapter (SQLite / PostgreSQL)
- [ ] Additional commands: `Reset`, `ChangeConfiguration`, `TriggerMessage`, `UnlockConnector`
- [ ] Security profiles 1 and 2 (Basic Auth, TLS)
- [ ] Smart charging (`SetChargingProfile`)
- [ ] Prometheus metrics endpoint

## License

Released under the [MIT License](LICENSE).
