#!/usr/bin/env bash
set -e

cleanup() {
  echo ""
  echo "Stopping robots..."
  kill $PID1 $PID2 $PID3 2>/dev/null
  echo "Stopping containers..."
  docker compose down
  echo "Done."
  exit 0
}
trap cleanup SIGINT SIGTERM

echo "=== Kärcher Robot Fleet Platform ==="
echo ""

# 1. Start the stack
echo "[1/3] Starting Docker stack..."
docker compose up --build -d
echo "  ✓ Mosquitto, Backend, Frontend running"
echo ""

# 2. Wait for backend to be ready
echo "[2/3] Waiting for backend health..."
for i in {1..15}; do
  if curl -s http://localhost:8000/robots > /dev/null 2>&1; then
    echo "  ✓ Backend ready"
    break
  fi
  sleep 1
done
echo ""

# 3. Start robot simulators
echo "[3/3] Starting robot simulators..."
python3 robot.py --broker tcp://localhost:1883 --id robot-01 &
PID1=$!
python3 robot.py --broker tcp://localhost:1883 --id robot-02 &
PID2=$!
python3 robot.py --broker tcp://localhost:1883 --id robot-03 &
PID3=$!
sleep 2
echo "  ✓ 3 robots connected (robot-01, robot-02, robot-03)"
echo ""

echo "=== Ready ==="
echo "  Dashboard: http://localhost:3000"
echo "  Backend:   http://localhost:8000"
echo "  MQTT:      tcp://localhost:1883"
echo ""
echo "Run tests:  pytest tests/ -v"
echo "Press Ctrl+C to stop everything."
echo ""

# Keep script alive so Ctrl+C triggers cleanup
wait
