"""
Backend service: bridges MQTT telemetry to WebSocket clients and relays
commands from clients to robots via MQTT. Persists telemetry to TimescaleDB.
"""

import asyncio
import json
import os
import logging
from typing import Dict, Set
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
import paho.mqtt.client as mqtt
import asyncpg

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MQTT_HOST = os.environ.get("MQTT_BROKER_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_BROKER_PORT", "1883"))
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://robot:robot@localhost:5432/telemetry")

app = FastAPI(title="Robot Fleet Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory current state of all robots
robot_state: Dict[str, dict] = {}

# Connected WebSocket clients
ws_clients: Set[WebSocket] = set()

# MQTT client
mqtt_client: mqtt.Client = None

# Database connection pool
db_pool: asyncpg.Pool = None


async def init_db():
    """Initialize TimescaleDB schema."""
    global db_pool
    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=2, max_size=10)
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS telemetry (
                time        TIMESTAMPTZ NOT NULL,
                robot_id    TEXT NOT NULL,
                battery_pct DOUBLE PRECISION,
                charge_state TEXT,
                mode        TEXT
            );
        """)
        # Convert to hypertable (TimescaleDB) — idempotent
        await conn.execute("""
            SELECT create_hypertable('telemetry', 'time', if_not_exists => TRUE);
        """)
        # Index for fast per-robot queries
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_telemetry_robot_time
            ON telemetry (robot_id, time DESC);
        """)
    logger.info("TimescaleDB schema initialized")


async def persist_telemetry(payload: dict):
    """Insert a telemetry record into TimescaleDB (non-blocking)."""
    if db_pool is None:
        return
    try:
        ts = payload.get("ts")
        time = datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else datetime.now(timezone.utc)
        await db_pool.execute(
            "INSERT INTO telemetry (time, robot_id, battery_pct, charge_state, mode) VALUES ($1, $2, $3, $4, $5)",
            time,
            payload.get("id"),
            payload.get("battery_pct"),
            payload.get("charge_state"),
            payload.get("mode"),
        )
    except Exception as e:
        logger.warning(f"Failed to persist telemetry: {e}")


async def broadcast(message: dict):
    """Send a message to all connected WebSocket clients."""
    dead = set()
    payload = json.dumps(message)
    for ws in ws_clients.copy():
        try:
            await ws.send_text(payload)
        except Exception:
            dead.add(ws)
    ws_clients.difference_update(dead)


def on_mqtt_connect(client, userdata, flags, reason_code, properties=None):
    logger.info(f"Connected to MQTT broker (rc={reason_code})")
    client.subscribe("robots/+/telemetry", qos=1)


def on_mqtt_message(client, userdata, msg):
    try:
        payload = json.loads(msg.payload.decode("utf-8"))
        robot_id = payload.get("id")
        if not robot_id:
            return

        robot_state[robot_id] = payload

        # Schedule broadcast to WebSocket clients
        loop = app.state.loop
        asyncio.run_coroutine_threadsafe(
            broadcast({"type": "telemetry", "data": payload}),
            loop
        )
        # Persist to TimescaleDB (async, non-blocking)
        asyncio.run_coroutine_threadsafe(persist_telemetry(payload), loop)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.warning(f"Malformed telemetry message: {e}")


@app.on_event("startup")
async def startup():
    app.state.loop = asyncio.get_event_loop()

    # Initialize database
    await init_db()

    global mqtt_client
    mqtt_client = mqtt.Client(
        client_id="backend-bridge",
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
    )
    mqtt_client.on_connect = on_mqtt_connect
    mqtt_client.on_message = on_mqtt_message

    mqtt_client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
    mqtt_client.loop_start()
    logger.info(f"MQTT client connecting to {MQTT_HOST}:{MQTT_PORT}")


@app.on_event("shutdown")
async def shutdown():
    if mqtt_client:
        mqtt_client.loop_stop()
        mqtt_client.disconnect()
    if db_pool:
        await db_pool.close()


@app.get("/api/robots")
async def get_robots():
    """Return the current state of all known robots."""
    return {"robots": list(robot_state.values())}


@app.get("/api/robots/{robot_id}/history")
async def get_history(
    robot_id: str,
    minutes: int = Query(default=10, ge=1, le=1440),
):
    """Return historical telemetry for a robot over the last N minutes."""
    if db_pool is None:
        return {"history": []}
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rows = await db_pool.fetch(
        """
        SELECT time, battery_pct, charge_state, mode
        FROM telemetry
        WHERE robot_id = $1 AND time >= $2
        ORDER BY time ASC
        """,
        robot_id, since,
    )
    return {
        "robot_id": robot_id,
        "history": [
            {
                "time": row["time"].isoformat(),
                "battery_pct": row["battery_pct"],
                "charge_state": row["charge_state"],
                "mode": row["mode"],
            }
            for row in rows
        ],
    }


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    ws_clients.add(ws)
    logger.info(f"WebSocket client connected ({len(ws_clients)} total)")

    # Send current state snapshot on connect
    try:
        await ws.send_text(json.dumps({
            "type": "snapshot",
            "data": list(robot_state.values())
        }))
    except Exception:
        ws_clients.discard(ws)
        return

    try:
        while True:
            raw = await ws.receive_text()
            try:
                message = json.loads(raw)
                msg_type = message.get("type")

                if msg_type == "command":
                    robot_id = message.get("robot_id")
                    cmd = message.get("cmd")
                    if robot_id and cmd:
                        topic = f"robots/{robot_id}/cmd"
                        mqtt_client.publish(
                            topic,
                            json.dumps(cmd).encode("utf-8"),
                            qos=1
                        )
                        logger.info(f"Relayed command to {topic}: {cmd}")
            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        ws_clients.discard(ws)
        logger.info(f"WebSocket client disconnected ({len(ws_clients)} total)")
