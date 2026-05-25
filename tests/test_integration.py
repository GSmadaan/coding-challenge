"""
Integration tests for the Robot Fleet system.

These tests prove:
1. A command sent through the WebSocket client reaches the robot via MQTT.
2. The robot's state changes in response.
3. The change is observable through the system (via WebSocket).

Prerequisites: The full stack must be running (docker compose up).
Run with: pytest tests/ -v
"""

import asyncio
import json
import time
import pytest
import paho.mqtt.client as mqtt
import websockets

MQTT_HOST = "localhost"
MQTT_PORT = 1883
WS_URL = "ws://localhost:8000/ws"
ROBOT_ID = "test-robot-integration"


class FakeRobot:
    """Simulates a robot connecting to the MQTT broker."""

    def __init__(self, robot_id: str):
        self.id = robot_id
        self.battery_pct = 50.0
        self.charge_state = "discharging"
        self.mode = "idle"
        self.commands_received = []

        self.client = mqtt.Client(
            client_id=f"fake-robot-{robot_id}",
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        )
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        client.subscribe(f"robots/{self.id}/cmd", qos=1)

    def _on_message(self, client, userdata, msg):
        try:
            cmd = json.loads(msg.payload.decode("utf-8"))
            self.commands_received.append(cmd)
            self._handle_command(cmd)
            self._publish_telemetry()
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass

    def _handle_command(self, cmd: dict):
        kind = cmd.get("cmd")
        if kind == "toggle_charge":
            self.charge_state = "charging" if self.charge_state == "discharging" else "discharging"
        elif kind == "set_mode":
            value = cmd.get("value")
            if value in {"idle", "working", "error"}:
                self.mode = value
        elif kind == "kick":
            self.battery_pct = min(100.0, self.battery_pct + 5.0)

    def _publish_telemetry(self):
        payload = {
            "id": self.id,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "battery_pct": self.battery_pct,
            "charge_state": self.charge_state,
            "mode": self.mode,
        }
        self.client.publish(
            f"robots/{self.id}/telemetry",
            json.dumps(payload).encode("utf-8"),
            qos=0,
        )

    def connect(self):
        self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
        self.client.loop_start()
        time.sleep(0.5)
        # Publish initial telemetry
        self._publish_telemetry()

    def disconnect(self):
        self.client.loop_stop()
        self.client.disconnect()


@pytest.fixture
def fake_robot():
    robot = FakeRobot(ROBOT_ID)
    robot.connect()
    time.sleep(1)  # Allow backend to pick up telemetry
    yield robot
    robot.disconnect()


@pytest.mark.timeout(15)
def test_robot_appears_in_system(fake_robot):
    """Test that a robot publishing telemetry appears in the backend state."""

    async def check():
        async with websockets.connect(WS_URL) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=5)
            msg = json.loads(raw)
            assert msg["type"] == "snapshot"
            robot_ids = [r["id"] for r in msg["data"]]
            assert ROBOT_ID in robot_ids

    asyncio.run(check())


@pytest.mark.timeout(15)
def test_command_reaches_robot_and_state_changes(fake_robot):
    """
    End-to-end test:
    1. Send a command through WebSocket
    2. Robot receives the command via MQTT
    3. Robot changes state and publishes updated telemetry
    4. Updated state is observable via WebSocket
    """

    async def run():
        async with websockets.connect(WS_URL) as ws:
            # Consume initial snapshot
            raw = await asyncio.wait_for(ws.recv(), timeout=5)
            snapshot = json.loads(raw)
            assert snapshot["type"] == "snapshot"

            # Verify robot starts in idle mode
            robot_data = next(
                (r for r in snapshot["data"] if r["id"] == ROBOT_ID), None
            )
            assert robot_data is not None
            assert robot_data["mode"] == "idle"

            # Send set_mode command via WebSocket
            await ws.send(json.dumps({
                "type": "command",
                "robot_id": ROBOT_ID,
                "cmd": {"cmd": "set_mode", "value": "working"},
            }))

            # Wait for the telemetry update reflecting the state change
            deadline = time.time() + 10
            while time.time() < deadline:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                msg = json.loads(raw)
                if msg["type"] == "telemetry" and msg["data"]["id"] == ROBOT_ID:
                    if msg["data"]["mode"] == "working":
                        # State change is observable
                        return
            pytest.fail("Did not observe state change within timeout")

    asyncio.run(run())
    # Also verify the robot received the command
    assert len(fake_robot.commands_received) > 0
    assert fake_robot.commands_received[-1] == {"cmd": "set_mode", "value": "working"}


@pytest.mark.timeout(15)
def test_toggle_charge_command(fake_robot):
    """Test that toggle_charge command works end-to-end."""

    assert fake_robot.charge_state == "discharging"

    async def run():
        async with websockets.connect(WS_URL) as ws:
            # Consume snapshot
            await asyncio.wait_for(ws.recv(), timeout=5)

            # Send toggle_charge
            await ws.send(json.dumps({
                "type": "command",
                "robot_id": ROBOT_ID,
                "cmd": {"cmd": "toggle_charge"},
            }))

            # Wait for update
            deadline = time.time() + 10
            while time.time() < deadline:
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                msg = json.loads(raw)
                if msg["type"] == "telemetry" and msg["data"]["id"] == ROBOT_ID:
                    if msg["data"]["charge_state"] == "charging":
                        return
            pytest.fail("Did not observe charge state change")

    asyncio.run(run())
    assert fake_robot.charge_state == "charging"


@pytest.mark.timeout(15)
def test_multiple_clients_see_same_update(fake_robot):
    """Test that when one client sends a command, another client observes the change."""

    async def run():
        async with websockets.connect(WS_URL) as client1, \
                   websockets.connect(WS_URL) as client2:
            # Both consume snapshot
            await asyncio.wait_for(client1.recv(), timeout=5)
            await asyncio.wait_for(client2.recv(), timeout=5)

            # Client 1 sends a command
            await client1.send(json.dumps({
                "type": "command",
                "robot_id": ROBOT_ID,
                "cmd": {"cmd": "kick"},
            }))

            # Client 2 should observe the battery increase
            deadline = time.time() + 10
            while time.time() < deadline:
                raw = await asyncio.wait_for(client2.recv(), timeout=5)
                msg = json.loads(raw)
                if msg["type"] == "telemetry" and msg["data"]["id"] == ROBOT_ID:
                    if msg["data"]["battery_pct"] == 55.0:
                        return
            pytest.fail("Client 2 did not observe the state change from Client 1's command")

    asyncio.run(run())
