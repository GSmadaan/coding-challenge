# Robot Fleet Telemetry Platform

A real-time robot fleet monitoring and control system. Operators see live robot state and send commands — all changes propagate instantly to
every connected client.

## Architecture

See [architecture.mmd](architecture.mmd) for the full production system design (Part 1), including Mermaid diagrams, tech-stack choices,
trade-offs, failure modes, and build order.

The production architecture includes:

- **Multi-AZ VPC** — Lambdas, Redis (Primary + Replica with auto-failover), DAX, and DLQ in private subnets across 2 AZs
- **AWS WAF** — rate limiting, IP blocking, SQL injection protection on API Gateway
- **CloudFront + S3** — frontend static hosting (no servers, global CDN)
- **AWS KMS** — encryption at rest for DynamoDB, Kinesis, Redis, S3, and Secrets Manager
- **Dead Letter Queue (SQS)** — captures failed Lambda processing for retry/debugging
- **EventBridge + Alert Lambda** — event-driven alerting with enrichment, deduplication, and persistence before SNS notification
- **CloudWatch + SNS** — monitoring and alerting for all critical components
- **DynamoDB DAX** — optional low-cost read cache alternative to Redis
- **S3 + Glacier** — DynamoDB TTL → Streams → Lambda → S3 archival; lifecycle policy moves data to Glacier after 90 days
- **Athena + Glue** — serverless SQL queries over archived telemetry in S3
- **VPC Endpoints** — private connectivity to DynamoDB and Kinesis without NAT Gateway costs

Diagram files: [architecture.mmd](architecture.mmd) (system overview), [sequence.mmd](sequence.mmd) (command flow).

## Quick Start

### Prerequisites

- Docker & Docker Compose
- Python 3.10+ (for running robot simulators and tests)
- `paho-mqtt` Python package (`pip install paho-mqtt`)

### One Command Start

```bash
./start.sh
```

This builds and starts the full stack + 3 robot simulators (robot-01, robot-02, robot-03). Press **Ctrl+C** to stop everything cleanly.

### Manual Start

```bash
docker compose up --build -d
python3 robot.py --broker tcp://localhost:1883 --id robot-01 &
python3 robot.py --broker tcp://localhost:1883 --id robot-02 &
python3 robot.py --broker tcp://localhost:1883 --id robot-03 &
```

### Services

| Service   | Port        | Description                   |
| --------- | ----------- | ----------------------------- |
| Mosquitto | 1883 / 9001 | MQTT broker (TCP / WebSocket) |
| TimescaleDB | 5432      | Time-series DB (PostgreSQL)   |
| Backend   | 8000        | FastAPI + WebSocket bridge    |
| Frontend  | 3000        | React dashboard (Nginx)       |

### Open the Dashboard

Navigate to [http://localhost:3000](http://localhost:3000) in your browser.

## Run Tests

```bash
# Ensure the stack is running first
docker compose up --build -d

# Install test dependencies
pip install -r tests/requirements.txt

# Run integration tests
pytest tests/ -v
```

**One command test** (after stack is up):

```bash
pytest tests/ -v
```

## Design Choices

| Choice                          | Rationale                                                                                                             |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| **Mosquitto**                   | Lightweight, well-known, easy to configure. Perfect for localhost prototype.                                          |
| **FastAPI + WebSocket**         | Async-native Python; single server handles both REST and WebSocket; excellent MQTT integration with paho-mqtt.        |
| **React (Vite)**                | Fast build, minimal boilerplate, reactive state updates map naturally to WebSocket messages.                          |
| **WebSocket (not SSE/polling)** | Bidirectional — clients both receive updates AND send commands over the same connection. Low latency.                 |
| **In-memory state**             | For a prototype, Redis adds complexity. The backend holds current state in a dict — instant reads, zero dependencies. |

## How It Works

```
┌─────────┐   MQTT    ┌───────────┐   MQTT    ┌─────────┐
│  Robot   │──────────▶│ Mosquitto │◀──────────│ Backend │
│(robot.py)│◀──────────│  Broker   │──────────▶│(FastAPI)│
└─────────┘  cmd topic └───────────┘ telemetry └────┬────┘
                                                     │ WebSocket
                                              ┌──────┴──────┐
                                              │   Frontend   │
                                              │  (React App) │
                                              └─────────────┘
```

1. Robots publish telemetry to `robots/<id>/telemetry` via MQTT
2. Backend subscribes to `robots/+/telemetry`, maintains current state
3. Backend pushes updates to all connected WebSocket clients
4. When a client sends a command, backend publishes to `robots/<id>/cmd` via MQTT
5. Robot receives command, changes state, emits updated telemetry
6. Updated telemetry flows back through the pipeline to all clients

## Trade-offs & Known Limitations

- **No authentication**: Prototype runs on localhost — no auth needed. Production design covers this in ARCHITECTURE.md.
- **Single backend instance**: No horizontal scaling. For production, use Redis for shared state + pub/sub.
- **No message ordering guarantees**: MQTT QoS 1 + in-order WebSocket delivery is sufficient for this use case.

## Historical Data (Extension — Implemented)

Telemetry is persisted in **TimescaleDB** (time-series PostgreSQL) and queryable via REST:

```bash
# Get last 5 minutes of telemetry for a robot
curl http://localhost:8000/api/robots/robot-01/history?minutes=5
```

**How it works:**
- Every MQTT telemetry message is asynchronously inserted into a `telemetry` hypertable
- `GET /api/robots/{id}/history?minutes=N` queries historical data (1–1440 min)
- The frontend displays a **battery sparkline chart** per robot (auto-refreshes every 5s)

The real-time pipeline is untouched — persistence is additive and non-blocking.

## What I'd Do Next (Given Another Day)

- Add Cognito/JWT auth to the WebSocket and REST endpoints
- Add robot disconnect detection (last-will + timeout)
- Horizontal scaling with Redis pub/sub for multi-instance backend
- E2E Cypress tests for the frontend
- Prometheus metrics + Grafana dashboard for observability
- Rate limiting on command relay
- Historical data retention policy (auto-delete > 30 days)
- Athena queries over S3-archived telemetry for analytics

## Project Structure

```
├── ARCHITECTURE.md          # Part 1: Production system design
├── architecture.mmd         # Mermaid diagram: system architecture
├── sequence.mmd             # Mermaid diagram: command flow
├── README.md                # This file
├── docker-compose.yml       # Single-command stack orchestration
├── robot.py                 # Provided robot simulator
├── backend/
│   ├── Dockerfile
│   ├── main.py              # FastAPI backend (MQTT ↔ WebSocket bridge)
│   └── requirements.txt
├── frontend/
│   ├── .npmrc               # npm registry config
│   ├── Dockerfile
│   ├── nginx.conf
│   ├── package.json
│   ├── vite.config.js
│   ├── index.html
│   └── src/
│       ├── main.jsx
│       └── App.jsx
├── mosquitto/
│   └── config/
│       └── mosquitto.conf
└── tests/
    ├── requirements.txt
    └── test_integration.py
```
