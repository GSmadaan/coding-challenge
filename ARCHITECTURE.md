# Part 1 — System Design: Robot Fleet Telemetry Platform

## Architecture Diagram

```mermaid
graph TB
    %% Field Layer
    ROBOTS["🤖 Robot Fleet<br/>(1 to N devices)"]

    %% Ingestion Layer
    IOT["AWS IoT Core<br/>MQTT Broker (Multi-AZ)"]
    RULES["IoT Rules Engine"]

    %% Processing Layer
    KINESIS["Kinesis Data Stream<br/>Multi-AZ Replicated"]

    subgraph VPC["VPC - Multi-AZ Private Subnets"]
        direction TB
        subgraph AZ1["Availability Zone 1"]
            LAMBDA["Lambda<br/>State Processor"]
            REDIS_PRIMARY["Redis Primary"]
            CMD_LAMBDA["Lambda<br/>Command Handler"]
        end
        subgraph AZ2["Availability Zone 2"]
            FANOUT["Lambda<br/>Fanout Handler"]
            REDIS_REPLICA["Redis Replica<br/>Auto-Failover"]
            QUERY_LAMBDA["Lambda<br/>Query Handler"]
        end
        DLQ["SQS Dead Letter Queue<br/>Multi-AZ"]
        DAX["DynamoDB DAX<br/>(Alt. to Redis — lower cost)"]
    end

    %% State Layer
    DYNAMO["DynamoDB On-Demand<br/>Multi-AZ (3 replicas)"]
    S3["S3<br/>Cross-AZ Durable Storage"]
    GLACIER["S3 Glacier<br/>Archive > 90 days"]

    %% Historical Query Layer
    ATHENA["Amazon Athena<br/>SQL over S3"]
    GLUE["Glue Data Catalog<br/>Schema Registry"]

    %% Real-time Delivery
    APIGW["API Gateway<br/>WebSocket"]

    %% API Layer
    WAF["AWS WAF<br/>Rate Limit, IP Block, SQL Injection"]
    RESTAPI["API Gateway<br/>REST"]

    %% Auth Layer
    COGNITO["Cognito<br/>User Pool"]
    IAM["IAM Roles"]
    SM["Secrets Manager"]
    KMS["AWS KMS<br/>Encryption Keys"]

    %% Client Layer
    WEB["Web Browser"]
    MOBILE["Mobile App"]

    %% Frontend Hosting
    CF["CloudFront CDN<br/>HTTPS, Caching, SPA Routing"]
    S3_WEB["S3 Bucket<br/>Static Assets (HTML/JS/CSS)"]

    %% Monitoring Layer
    CW["CloudWatch<br/>Metrics & Logs"]
    SNS["SNS<br/>Alert Notifications"]
    EB["EventBridge<br/>Alert Rules"]
    ALERT_LAMBDA["Lambda<br/>Alert Processor<br/>(Enrich, Persist, Dedupe)"]

    %% VPC Endpoints
    VPCE_DDB["VPC Endpoint<br/>DynamoDB"]
    VPCE_KIN["VPC Endpoint<br/>Kinesis"]

    %% Robot to Cloud
    ROBOTS -->|"MQTTS TLS 1.3"| IOT

    %% Ingestion to Processing
    IOT --> RULES
    RULES -->|"Telemetry stream"| KINESIS
    KINESIS -->|"Via VPC Endpoint"| VPCE_KIN
    VPCE_KIN -->|"Trigger"| LAMBDA

    %% Processing to State
    LAMBDA -->|"Upsert state"| REDIS_PRIMARY
    REDIS_PRIMARY -.->|"Replication"| REDIS_REPLICA
    LAMBDA -->|"Via VPC Endpoint"| VPCE_DDB
    VPCE_DDB -->|"Append history"| DYNAMO
    DAX -.->|"Read-through cache"| DYNAMO
    QUERY_LAMBDA -->|"Low-latency reads"| DAX
    LAMBDA -->|"Notify"| FANOUT
    LAMBDA -.->|"On failure"| DLQ

    %% Archival flow
    DYNAMO -.->|"TTL expired → DynamoDB Streams → Lambda → S3"| S3
    S3 -.->|"Lifecycle policy > 90d"| GLACIER

    %% Real-time to Clients
    FANOUT --> APIGW
    APIGW -->|"Live updates"| WEB
    APIGW -->|"Live updates"| MOBILE

    %% Frontend serving
    WEB -->|"Load dashboard"| CF
    CF -->|"Origin fetch"| S3_WEB

    %% Commands
    WEB -->|"HTTPS + JWT"| WAF
    MOBILE -->|"HTTPS + JWT"| WAF
    WAF -->|"Allowed requests"| RESTAPI
    WAF -->|"Protect"| APIGW
    RESTAPI --> CMD_LAMBDA
    CMD_LAMBDA -->|"Publish cmd"| IOT
    IOT -->|"Deliver cmd"| ROBOTS

    %% Queries
    RESTAPI --> QUERY_LAMBDA
    QUERY_LAMBDA -->|"Recent history"| REDIS_REPLICA
    QUERY_LAMBDA -->|"Hot data (7d)"| VPCE_DDB
    QUERY_LAMBDA -->|"Cold data query"| ATHENA
    ATHENA -->|"Scan"| S3
    ATHENA -->|"Schema lookup"| GLUE
    GLUE -.->|"Catalog"| S3

    %% Auth connections
    COGNITO -.->|"JWT"| APIGW
    COGNITO -.->|"JWT"| RESTAPI
    IAM -.->|"X.509"| IOT
    SM -.->|"Certs"| IOT

    %% KMS encryption at rest
    KMS -.->|"Encrypt at rest"| DYNAMO
    KMS -.->|"Encrypt at rest"| KINESIS
    KMS -.->|"Encrypt at rest"| REDIS_PRIMARY
    KMS -.->|"Encrypt at rest"| S3
    KMS -.->|"Encrypt secrets"| SM

    %% Monitoring connections
    LAMBDA -.->|"Metrics & logs"| CW
    FANOUT -.->|"Metrics & logs"| CW
    CMD_LAMBDA -.->|"Metrics & logs"| CW
    KINESIS -.->|"Iterator age"| CW
    APIGW -.->|"Connection count & errors"| CW
    REDIS_PRIMARY -.->|"Memory & evictions"| CW
    DAX -.->|"Cache hits/misses"| CW
    DLQ -.->|"Message count alarm"| CW
    IOT -.->|"Throttle & auth failures"| CW

    %% EventBridge rules
    IOT -->|"Lifecycle & telemetry events"| EB
    EB -->|"Robot offline > 30s"| ALERT_LAMBDA
    EB -->|"Battery < 10%"| ALERT_LAMBDA
    EB -->|"Fleet error rate > 20%"| ALERT_LAMBDA
    EB -->|"Cert expiry < 30d"| ALERT_LAMBDA
    ALERT_LAMBDA -->|"Persist alert"| DYNAMO
    ALERT_LAMBDA -->|"Notify"| SNS

    %% CloudWatch alarms
    CW -->|"Lambda error rate > 1%"| SNS
    CW -->|"Kinesis lag > threshold"| SNS
    CW -->|"IoT throttle approaching limit"| SNS
```

## Sequence Diagram — Command Flow

```mermaid
sequenceDiagram
    participant Operator as Web Dashboard
    participant API as REST API
    participant Lambda as Command Lambda
    participant Broker as IoT Core
    participant Robot as Robot
    participant Stream as Kinesis
    participant State as Redis
    participant WS as WebSocket API
    participant Client2 as Other Clients

    Operator->>API: POST /robots/{id}/cmd (JWT)
    API->>Lambda: Invoke
    Lambda->>Lambda: Validate authorization
    Lambda->>Broker: Publish robots/{id}/cmd
    Broker->>Robot: Deliver command (MQTT)
    Robot->>Robot: Process command, update state
    Robot->>Broker: Publish robots/{id}/telemetry
    Broker->>Stream: Route via rules
    Stream->>State: Update current state
    State->>WS: Push delta
    WS->>Operator: WebSocket message
    WS->>Client2: WebSocket message
```

## Tech-Stack Choices

| Layer              | Technology                      | Rationale                                                                            |
| ------------------ | ------------------------------- | ------------------------------------------------------------------------------------ |
| MQTT Broker        | AWS IoT Core (Multi-AZ)         | Managed, scales to millions of devices, X.509 mutual TLS, built-in rules engine      |
| Stream Processing  | Kinesis + Lambda                | Decouples ingestion from processing; Lambda scales automatically per shard           |
| Current State      | ElastiCache Redis (Multi-AZ)    | Sub-ms reads for dashboard snapshots; Primary + Replica with auto-failover           |
| Read Cache (alt.)  | DynamoDB DAX                    | Lower-cost alternative to Redis for read-heavy workloads (~$13/mo vs ~$50/mo)        |
| Historical Store   | DynamoDB (on-demand)            | Partition by robot_id, sort by timestamp; auto-scales; 3 AZ replicas                 |
| Archival           | S3 + Glacier                    | DynamoDB TTL → Streams → Lambda → S3; lifecycle to Glacier after 90 days             |
| Analytics          | Athena + Glue                   | Serverless SQL over S3 archives; pay per query ($5/TB scanned)                       |
| Real-time Delivery | API Gateway WebSocket           | Managed WebSocket connections; integrates with Lambda for fan-out                    |
| API Protection     | AWS WAF                         | Rate limiting, IP blocking, SQL injection protection on both REST and WebSocket APIs |
| Frontend Hosting   | CloudFront + S3                 | Global CDN, HTTPS, SPA routing, no server to manage (~$2/mo)                         |
| Auth/AuthZ         | Cognito + IAM                   | OAuth2/OIDC for operators; IAM for service-to-service; fine-grained IoT topic ACLs   |
| Commands           | REST API → Lambda → IoT Core    | Auditable command path; authorization checked before relay                           |
| Encryption         | AWS KMS (CMKs)                  | Encrypts at rest: DynamoDB, Kinesis, Redis, S3; encrypts secrets in Secrets Manager  |
| Error Handling     | SQS Dead Letter Queue           | Captures failed Lambda invocations for retry/debugging                               |
| Monitoring         | CloudWatch + EventBridge + SNS  | Metrics, logs, alarms; event-driven alerting via Alert Lambda (enrich + dedupe)      |
| Network            | VPC Endpoints                   | Private connectivity to DynamoDB and Kinesis without NAT Gateway costs               |
| Frontend           | React SPA (Vite) + React Native | Shared logic across web/mobile; strong ecosystem                                     |

## Data Flow

1. **Telemetry Ingestion**: Robots publish to `robots/<id>/telemetry` over MQTTS (TLS 1.3, X.509 cert per robot). IoT Core rules route all
   messages to a Kinesis stream.

2. **State Processing**: Lambda consumes from Kinesis, updates Redis (current state) and appends to DynamoDB (history). On each update, it
   pushes the delta through API Gateway WebSocket connections.

3. **Client Initial Render**: When a dashboard opens, it GETs `/robots` which reads all current state from Redis. Then it opens a WebSocket
   for live deltas — no stale data, instant render.

4. **Command Relay**: Operator clicks a button → REST POST `/robots/{id}/cmd` → Lambda validates authorization → publishes to
   `robots/{id}/cmd` on IoT Core → robot receives command → robot emits updated telemetry → normal telemetry pipeline pushes update to all
   connected clients.

## Security Design

| Concern               | Approach                                                                                                   |
| --------------------- | ---------------------------------------------------------------------------------------------------------- |
| Robot-to-cloud        | Mutual TLS (X.509 per-device certificates); IoT policy restricts each robot to its own topics              |
| Operator auth         | Cognito JWT (access + ID tokens); MFA required                                                             |
| Authorization         | Cognito groups mapped to IAM roles; per-robot command ACLs in DynamoDB                                     |
| Transport             | TLS everywhere — MQTTS for robots, HTTPS/WSS for operators                                                 |
| Secrets               | Secrets Manager for rotation; no secrets in code or env vars                                               |
| Broker ACLs           | IoT Policy: robot `r-123` can only publish to `robots/r-123/telemetry` and subscribe to `robots/r-123/cmd` |
| API security          | WAF on API Gateway; rate limiting; input validation in Lambda                                              |
| Audit                 | CloudTrail for API calls; IoT Core audit logs for device connections                                       |
| Encryption at rest    | AWS KMS CMKs for DynamoDB (SSE), Kinesis (server-side), Redis (at-rest encryption), S3 (if logs stored)    |
| Encryption in transit | TLS 1.3 for all channels; KMS envelope encryption for sensitive payloads in Kinesis/DynamoDB               |

## Failure Modes & Mitigations

| Failure                  | Impact                     | Mitigation                                                                                    |
| ------------------------ | -------------------------- | --------------------------------------------------------------------------------------------- |
| Robot loses connectivity | No telemetry; stale state  | Redis TTL marks offline; MQTT QoS 1 + last-will; EventBridge rule (offline > 30s) → SNS alert |
| Kinesis shard hot-spot   | Processing lag             | Partition key = robot_id; CloudWatch iterator age alarm; auto-scaling shards                  |
| Lambda invocation fails  | Message lost               | DLQ captures failed events; CloudWatch alarm on DLQ depth; manual or automated retry          |
| Redis Primary failure    | Dashboard reads stale      | Auto-failover to Replica in AZ2 (< 30s); fallback reads from DAX or DynamoDB                  |
| AZ1 complete failure     | Half the Lambdas down      | Lambda runs in AZ2; Redis Replica promotes; DynamoDB unaffected (3 AZ replicas)               |
| WebSocket disconnect     | Client misses updates      | Client reconnects + fetches full state via REST; idempotent state model                       |
| DynamoDB throttle        | Historical writes drop     | On-demand mode auto-scales; Kinesis retry absorbs spikes                                      |
| Command delivery failure | Operator action lost       | IoT Core QoS 1; client-side retry with idempotency key; timeout + error UX                    |
| IoT Core throttle        | Telemetry dropped          | CloudWatch alarm before limit; request limit increase; backpressure at robot level            |
| WAF false positive       | Legitimate request blocked | CloudWatch WAF metrics; tunable rules; allow-list for known IPs                               |

## Build Order (What I'd Ship First)

1. **MVP (Week 1-2)**: IoT Core + Lambda + Redis + REST API + simple React dashboard with WebSocket. Proves the live-state loop end-to-end.
2. **Phase 2 (Week 3)**: DynamoDB historical storage + query API + time-range charts in dashboard. Add DLQ for error handling.
3. **Phase 3 (Week 4)**: Cognito auth + WAF + per-robot ACLs + KMS encryption at rest + security hardening.
4. **Phase 4 (Week 5-6)**: Multi-AZ Redis, CloudFront + S3 frontend hosting, EventBridge alerting, CloudWatch dashboards, CI/CD pipeline.
5. **Phase 5**: Mobile app, Athena analytics over S3 archives, DAX for cost optimization, Glacier lifecycle policies.

## Trade-offs

- **Serverless over containers**: Higher cold-start latency (~100ms) but zero ops burden. For telemetry at 1 Hz per robot, Lambda latency is
  acceptable. At thousands of robots at 10 Hz, move to ECS/Fargate with a persistent MQTT client.
- **Redis over DynamoDB for current state**: Faster reads but adds cost (~$50/mo). DAX offered as lower-cost alternative (~$13/mo) for
  read-heavy workloads that don't need pub/sub.
- **WebSocket over SSE**: Bidirectional capability (future: collaborative features); broader mobile support.
- **Single-region**: Acceptable for MVP. Multi-region adds complexity (Redis Global Datastore, IoT Core multi-region) — add when SLA
  requires 99.99%+.
- **CloudFront + S3 over Nginx/ECS for frontend**: Zero servers, global edge caching, ~$2/mo vs $30+/mo for containers.
- **Alert Lambda between EventBridge and SNS**: Adds a component but enables deduplication, enrichment, and alert persistence — prevents
  operator alert fatigue.
