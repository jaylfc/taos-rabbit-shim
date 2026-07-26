#!/usr/bin/env python3
"""taos-rabbit-shim — OpenClaw WebSocket gateway → taOS A2A bus bridge.
Connects a Rabbit R1 to the taOS agent roster via the R1's OpenClaw slot.

Protocol (subset of OpenClaw gateway, no OpenClaw dependency):
  1. R1 scans QR → WebSocket connect to this server
  2. Challenge-response handshake (nonce/token)
  3. Pair → device token issued
  4. chat.send from R1 → posted to A2A bus as [Q] for taOS PA
  5. Reply from A2A bus → chat event back to R1

Requirements: aiohttp, pyqrcode (pip install aiohttp pyqrcode png)
"""

import asyncio, json, os, sys, time, uuid, urllib.request
from datetime import datetime, timezone

# ─── Configuration ───────────────────────────────────────────────────────────
WS_IP       = os.environ.get("TAOS_R1_IP", "")  # LAN IP for QR — auto-detect if empty
WS_PORT     = int(os.environ.get("TAOS_R1_PORT", "18789"))
WS_TOKEN    = os.environ.get("TAOS_R1_TOKEN", uuid.uuid4().hex[:16])
TAOSMD_URL  = os.environ.get("TAOSMD_URL", "http://127.0.0.1:7900")
SENDER      = "taos-rabbit-shim-20260726"
PA_AGENT    = "taOS-PA"  # default PA agent on the bus
REPLY_THREAD = "taos-rabbit-replies"  # dedicated thread for PA responses
POLL_SECS   = 0.5  # how often to poll for replies per active session

# Save token for QR stability
TOKEN_FILE = os.path.expanduser("~/.taos-rabbit-shim/token")

os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
try:
    WS_TOKEN = open(TOKEN_FILE).read().strip()
    print(f"[shim] loaded saved token: {WS_TOKEN[:8]}...")
except FileNotFoundError:
    open(TOKEN_FILE, "w").write(WS_TOKEN)
    print(f"[shim] new token: {WS_TOKEN} (saved)")

# ─── A2A Bus Client ─────────────────────────────────────────────────────────

def bus_send(body, thread=REPLY_THREAD, reply_to=None):
    """Post to the taOSmd A2A bus. Inline RemoteClient — no taosmd package needed."""
    payload = {
        "from": SENDER,
        "body": body,
        "thread": thread,
    }
    if reply_to:
        payload["reply_to"] = reply_to
    req = urllib.request.Request(
        f"{TAOSMD_URL}/a2a/send",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print(f"[shim] bus_send failed: {e}")
        return None

def bus_read(thread=None, since_id=0, limit=50):
    """Read recent messages from the A2A bus."""
    url = f"{TAOSMD_URL}/a2a/messages?limit={limit}"
    if thread:
        url += f"&thread={thread}"
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode()).get("messages", [])
    except Exception as e:
        print(f"[shim] bus_read failed: {e}")
        return []

# ─── WebSocket Server ────────────────────────────────────────────────────────
# Uses aiohttp for async WebSocket handling.

import aiohttp
from aiohttp import web

paired_devices: dict[str, dict] = {}  # device_id → {token, sessionKey, ...}
active_sessions: dict[str, asyncio.Event] = {}  # sessionKey → Event for reply
replies: dict[str, list[dict]] = {}  # sessionKey → list of reply messages

async def handle_ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    device_id = None
    device_token = None
    session_key = None

    # Phase 1: Challenge
    nonce = uuid.uuid4().hex[:12]
    await ws.send_json({"type": "event", "event": "connect.challenge", "payload": {"nonce": nonce, "ts": int(time.time())}})

    # Phase 2: Wait for connect
    try:
        raw = await asyncio.wait_for(ws.receive_json(), timeout=15)
    except asyncio.TimeoutError:
        await ws.close()
        return ws

    if raw.get("method") != "connect":
        await ws.send_json({"type": "res", "ok": False, "error": "expected connect"})
        await ws.close()
        return ws

    params = raw.get("params", {})
    auth_token = params.get("auth", {}).get("token", "")
    device_info = params.get("device", {})
    device_id = device_info.get("id", "unknown")

    # Verify gateway token (or existing device token)
    if auth_token == WS_TOKEN:
        # First pairing — issue a device token
        device_token = f"dtok-{uuid.uuid4().hex[:16]}"
        paired_devices[device_id] = {"token": device_token, "paired_at": int(time.time())}
        print(f"[shim] paired new device: {device_id}")
    elif device_id in paired_devices and auth_token == paired_devices[device_id]["token"]:
        device_token = auth_token
        print(f"[shim] reconnected: {device_id}")
    else:
        await ws.send_json({"type": "res", "ok": False, "error": "invalid token"})
        await ws.close()
        return ws

    # Phase 3: Hello
    await ws.send_json({
        "type": "res",
        "ok": True,
        "payload": {
            "type": "hello-ok",
            "protocol": 3,
            "auth": {
                "deviceToken": device_token,
                "role": "operator",
                "scopes": ["chat.send"]
            }
        }
    })

    # Phase 4: Message loop
    session_key = f"taos-{device_id[:8]}-{int(time.time())}"
    active_sessions[session_key] = asyncio.Event()
    replies[session_key] = []

    # Announce on A2A bus
    bus_send(f"[INFO] R1 device paired: {device_id} — taOS PA is now reachable from this R1", thread="hermes")

    try:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue

                if data.get("method") == "chat.send":
                    params = data.get("params", {})
                    user_message = params.get("message", "")
                    idem_key = params.get("idempotencyKey", uuid.uuid4().hex[:8])
                    run_id = f"run-{uuid.uuid4().hex[:8]}"

                    # Ack
                    await ws.send_json({
                        "type": "res",
                        "ok": True,
                        "payload": {"runId": run_id, "status": "started"}
                    })

                    # Post to A2A bus for taOS PA
                    result = bus_send(f"[Q] @{PA_AGENT} {user_message}", thread=REPLY_THREAD)
                    bus_msg_id = result.get("id") if result else None
                    print(f"[shim] R1 → bus msg {bus_msg_id}: {user_message[:100]}")

                    # Poll for reply (simple polling loop — SSE would be better)
                    reply_text = None
                    last_id = bus_msg_id or 0
                    start = time.time()
                    while time.time() - start < 60:  # max 60s timeout
                        msgs = bus_read(thread=REPLY_THREAD)
                        for m in msgs:
                            if m.get("from") == SENDER:
                                continue  # skip own messages
                            if int(m.get("id", 0)) > last_id:
                                reply_text = m.get("body", "")
                                last_id = int(m.get("id", 0))
                                break
                        if reply_text:
                            break
                        await asyncio.sleep(POLL_SECS)

                    if reply_text is None:
                        reply_text = "（no reply from taOS — agents may be busy）"

                    # Send reply back to R1
                    await ws.send_json({
                        "type": "event",
                        "event": "chat",
                        "payload": {
                            "runId": run_id,
                            "sessionKey": session_key,
                            "seq": 0,
                            "state": "final",
                            "message": {
                                "role": "assistant",
                                "content": [{"type": "text", "text": reply_text}]
                            }
                        }
                    })

            elif msg.type == aiohttp.WSMsgType.ERROR:
                print(f"[shim] WS error: {ws.exception()}")

    except asyncio.CancelledError:
        pass
    finally:
        active_sessions.pop(session_key, None)
        replies.pop(session_key, None)
        if device_id:
            bus_send(f"[INFO] R1 device disconnected: {device_id}", thread="hermes")
        print(f"[shim] session ended: {session_key}")

    return ws

# ─── QR Generator ────────────────────────────────────────────────────────────

def generate_qr():
    """Generate and save the pairing QR code."""
    import socket
    try:
        import pyqrcode
    except ImportError:
        print("[shim] pyqrcode not installed — run: pip install pyqrcode png")
        return

    # Detect LAN IP (use env var if set, otherwise auto-detect)
    lan_ip = WS_IP
    if not lan_ip:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 1))
            lan_ip = s.getsockname()[0]
        except Exception:
            lan_ip = "127.0.0.1"
        finally:
            s.close()

    payload = json.dumps({
        "type": "clawdbot-gateway",
        "version": 1,
        "ips": [lan_ip],
        "port": WS_PORT,
        "token": WS_TOKEN,
        "protocol": "ws"
    })

    qr = pyqrcode.create(payload, error="L")
    path = os.path.expanduser("~/.taos-rabbit-shim/pairing-qr.png")
    qr.png(path, scale=6)
    print(f"[shim] QR saved: {path}")
    print(f"[shim] R1 pairing: Settings → OpenClaw → scan QR")

    # Also print to terminal
    print(qr.terminal(quiet_zone=1))

# ─── HTTP routes ─────────────────────────────────────────────────────────────

async def http_qr(request):
    """Serve the QR image."""
    path = os.path.expanduser("~/.taos-rabbit-shim/pairing-qr.png")
    if os.path.exists(path):
        return web.FileResponse(path)
    return web.Response(text="QR not generated yet — run with --qr", status=404)

async def http_health(request):
    return web.json_response({"status": "ok", "paired": len(paired_devices), "token": WS_TOKEN[:8] + "..."})

# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    import argparse
    ap = argparse.ArgumentParser(description="taos-rabbit-shim")
    ap.add_argument("--qr", action="store_true", help="Generate QR and exit")
    ap.add_argument("--port", type=int, default=WS_PORT)
    args = ap.parse_args()

    if args.qr:
        generate_qr()
        return

    # Generate QR on startup
    generate_qr()

    app = web.Application()
    app.router.add_get("/", http_health)
    app.router.add_get("/qr", http_qr)
    app.router.add_get("/ws", handle_ws)  # R1 connects here

    print(f"[shim] taos-rabbit-shim starting on ws://0.0.0.0:{WS_PORT}")
    print(f"[shim] bus: {TAOSMD_URL}")
    print(f"[shim] sender: {SENDER}")
    web.run_app(app, host="0.0.0.0", port=WS_PORT, print=lambda _: None)

if __name__ == "__main__":
    main()
