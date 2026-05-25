import React, { useEffect, useRef, useState } from 'react';

const WS_URL = `ws://${window.location.hostname}:8000/ws`;
const API_BASE = `http://${window.location.hostname}:8000`;

function App() {
  const [robots, setRobots] = useState({});
  const [connected, setConnected] = useState(false);
  const wsRef = useRef(null);

  useEffect(() => {
    let ws;
    let reconnectTimer;

    function connect() {
      ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        reconnectTimer = setTimeout(connect, 2000);
      };
      ws.onerror = () => ws.close();

      ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === 'snapshot') {
          const state = {};
          msg.data.forEach((r) => {
            state[r.id] = r;
          });
          setRobots(state);
        } else if (msg.type === 'telemetry') {
          setRobots((prev) => ({ ...prev, [msg.data.id]: msg.data }));
        }
      };
    }

    connect();
    return () => {
      clearTimeout(reconnectTimer);
      if (ws) ws.close();
    };
  }, []);

  function sendCommand(robotId, cmd) {
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(
        JSON.stringify({
          type: 'command',
          robot_id: robotId,
          cmd: cmd,
        }),
      );
    }
  }

  const robotList = Object.values(robots).sort((a, b) => a.id.localeCompare(b.id));

  return (
    <div style={styles.container}>
      <header style={styles.header}>
        <h1 style={styles.title}>Robot Fleet Dashboard</h1>
        <span style={{ ...styles.badge, backgroundColor: connected ? '#22c55e' : '#ef4444' }}>
          {connected ? 'Connected' : 'Disconnected'}
        </span>
      </header>

      {robotList.length === 0 ? (
        <p style={styles.empty}>
          No robots connected. Start a robot with: <code>python3 robot.py --broker tcp://localhost:1883</code>
        </p>
      ) : (
        <div style={styles.grid}>
          {robotList.map((robot) => (
            <RobotCard key={robot.id} robot={robot} sendCommand={sendCommand} />
          ))}
        </div>
      )}
    </div>
  );
}

function RobotCard({ robot, sendCommand }) {
  const modeColor = robot.mode === 'working' ? '#3b82f6' : robot.mode === 'error' ? '#ef4444' : '#6b7280';
  const chargeColor = robot.charge_state === 'charging' ? '#22c55e' : '#f59e0b';
  const [history, setHistory] = useState([]);

  useEffect(() => {
    let interval;
    function fetchHistory() {
      fetch(`${API_BASE}/api/robots/${robot.id}/history?minutes=5`)
        .then((r) => r.json())
        .then((data) => setHistory(data.history || []))
        .catch(() => {});
    }
    fetchHistory();
    interval = setInterval(fetchHistory, 5000);
    return () => clearInterval(interval);
  }, [robot.id]);

  return (
    <div style={styles.card}>
      <div style={styles.cardHeader}>
        <h3 style={styles.robotId}>{robot.id}</h3>
        <span style={{ ...styles.modeBadge, backgroundColor: modeColor }}>{robot.mode}</span>
      </div>

      <div style={styles.stats}>
        <div style={styles.stat}>
          <span style={styles.statLabel}>Battery</span>
          <div style={styles.batteryBar}>
            <div
              style={{
                ...styles.batteryFill,
                width: `${robot.battery_pct}%`,
                backgroundColor: robot.battery_pct > 20 ? '#22c55e' : '#ef4444',
              }}
            />
          </div>
          <span style={styles.statValue}>{robot.battery_pct}%</span>
        </div>
        <div style={styles.stat}>
          <span style={styles.statLabel}>Charge State</span>
          <span style={{ ...styles.statValue, color: chargeColor }}>{robot.charge_state}</span>
        </div>
        <div style={styles.stat}>
          <span style={styles.statLabel}>Last Update</span>
          <span style={styles.statValue}>{robot.ts ? new Date(robot.ts).toLocaleTimeString() : '-'}</span>
        </div>
      </div>

      {history.length > 1 && <BatteryChart data={history} />}

      <div style={styles.actions}>
        <button style={styles.btn} onClick={() => sendCommand(robot.id, { cmd: 'toggle_charge' })}>
          Toggle Charge
        </button>
        <button
          style={{ ...styles.btn, backgroundColor: '#3b82f6' }}
          onClick={() => sendCommand(robot.id, { cmd: 'set_mode', value: 'working' })}
        >
          Set Working
        </button>
        <button
          style={{ ...styles.btn, backgroundColor: '#6b7280' }}
          onClick={() => sendCommand(robot.id, { cmd: 'set_mode', value: 'idle' })}
        >
          Set Idle
        </button>
        <button style={{ ...styles.btn, backgroundColor: '#f59e0b' }} onClick={() => sendCommand(robot.id, { cmd: 'kick' })}>
          Kick (+5%)
        </button>
      </div>
    </div>
  );
}

function BatteryChart({ data }) {
  const width = 280;
  const height = 60;
  const padding = 4;
  const points = data.map((d, i) => {
    const x = padding + (i / (data.length - 1)) * (width - 2 * padding);
    const y = height - padding - (d.battery_pct / 100) * (height - 2 * padding);
    return `${x},${y}`;
  });
  const polyline = points.join(' ');

  return (
    <div style={{ marginBottom: 12 }}>
      <span style={{ color: '#9ca3af', fontSize: 11 }}>Battery (last 5 min)</span>
      <svg width={width} height={height} style={{ display: 'block', marginTop: 4 }}>
        <polyline points={polyline} fill="none" stroke="#22c55e" strokeWidth="2" strokeLinejoin="round" />
      </svg>
    </div>
  );
}

const styles = {
  container: {
    fontFamily: '-apple-system, BlinkMacSystemFont, sans-serif',
    maxWidth: 1200,
    margin: '0 auto',
    padding: 20,
    backgroundColor: '#111827',
    minHeight: '100vh',
    color: '#f9fafb',
  },
  header: { display: 'flex', alignItems: 'center', gap: 16, marginBottom: 24 },
  title: { margin: 0, fontSize: 24 },
  badge: { padding: '4px 12px', borderRadius: 12, fontSize: 12, fontWeight: 600, color: '#fff' },
  empty: { color: '#9ca3af', textAlign: 'center', marginTop: 60, fontSize: 16 },
  grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340, 1fr))', gap: 16 },
  card: { backgroundColor: '#1f2937', borderRadius: 12, padding: 20, border: '1px solid #374151' },
  cardHeader: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 },
  robotId: { margin: 0, fontSize: 16, fontFamily: 'monospace' },
  modeBadge: { padding: '2px 10px', borderRadius: 8, fontSize: 11, fontWeight: 600, color: '#fff', textTransform: 'uppercase' },
  stats: { marginBottom: 16 },
  stat: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 },
  statLabel: { color: '#9ca3af', fontSize: 13 },
  statValue: { fontSize: 14, fontWeight: 500 },
  batteryBar: { flex: 1, height: 8, backgroundColor: '#374151', borderRadius: 4, margin: '0 12px', overflow: 'hidden' },
  batteryFill: { height: '100%', borderRadius: 4, transition: 'width 0.3s ease' },
  actions: { display: 'flex', flexWrap: 'wrap', gap: 8 },
  btn: {
    padding: '6px 12px',
    border: 'none',
    borderRadius: 6,
    fontSize: 12,
    fontWeight: 500,
    cursor: 'pointer',
    color: '#fff',
    backgroundColor: '#059669',
  },
};

export default App;
