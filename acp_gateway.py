#!/usr/bin/env python3
"""taOS ACP Gateway — JSON-RPC stdio server for rabbit agent.
Single persistent session per slot. All messages route to @taOS-PA on the A2A bus.

Protocol: ACP (Agent Communication Protocol) — JSON-RPC 2.0 over stdin/stdout.
"""
import json, os, sys, uuid, urllib.request, urllib.error, time, threading

BUS_URL   = os.environ.get("TAOSMD_URL", "http://192.168.6.123:7900")
CONFIG    = os.path.expanduser("~/.taos-rabbit-bridge/config.json")
OWN_ID    = "taos-rabbit-bridge"

DEFAULT_SLOT_AGENTS = {
    "hermes":   "taOS-PA",    # slot 1 → PA
    "claude":   "taOS-dev",   # slot 2
    "openclaw": "taOS-PA",    # slot 3 → PA
}

def slot_name():
    name = os.path.basename(sys.argv[0])
    return name if name in ("hermes", "claude", "openclaw") else "hermes"

def target_agent():
    slot = slot_name()
    try:
        cfg = json.load(open(CONFIG))
        return cfg.get("slots", {}).get(slot, DEFAULT_SLOT_AGENTS[slot])
    except Exception:
        return DEFAULT_SLOT_AGENTS.get(slot, "taOS-PA")

def bus_send(body, thread="taos-rabbit-replies"):
    try:
        req = urllib.request.Request(
            f"{BUS_URL}/a2a/send",
            data=json.dumps({"from": OWN_ID, "body": body, "thread": thread}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print(f"[acp-gw] bus_send: {e}", file=sys.stderr)
        return None

def bus_read(thread="taos-rabbit-replies", since_id=0, limit=20):
    try:
        req = urllib.request.Request(f"{BUS_URL}/a2a/messages?thread={thread}&limit={limit}")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode()).get("messages", [])
    except Exception:
        return []

class ACPServer:
    def __init__(self):
        self.initialized = False
        self.session_id = str(uuid.uuid4())  # ONE persistent session per slot
        self.agent = target_agent()
        self.last_bus_id = 0
        self.slot = slot_name()

    def run(self):
        print(f"[acp-gw] slot={self.slot} agent=@{self.agent} session={self.session_id[:8]}", file=sys.stderr)
        for line in sys.stdin:
            line = line.strip()
            if not line: continue
            try: req = json.loads(line)
            except: continue
            resp = self.dispatch(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()

    def dispatch(self, req):
        method = req.get("method", "")
        rid = req.get("id")
        params = req.get("params", {})

        if method == "initialize":
            self.initialized = True
            return self._ok(rid, {"protocolVersion": 1,
                "serverInfo": {"name": "taos-rabbit-bridge", "version": "0.2.0"},
                "capabilities": {"prompt": True}})

        if not self.initialized:
            return self._err(rid, -32001, "not initialized")

        # ALL session requests return the SAME persistent session
        if method in ("session/new", "session/load", "session/resume"):
            return self._ok(rid, {"session_id": self.session_id})

        if method == "session/prompt":
            text = self._extract(params.get("prompt", []))
            if not text:
                return self._ok(rid, {"stop_reason": "end_turn"})

            msg = bus_send(f"[Q] @{self.agent} {text}")
            msg_id = msg.get("id") if msg else None

            # Wait for reply from @taOS-PA
            reply = None
            since = msg_id or self.last_bus_id
            deadline = time.time() + 90
            while time.time() < deadline:
                msgs = bus_read(thread="taos-rabbit-replies", limit=30)
                for m in msgs:
                    mid = int(m.get("id", 0))
                    mfrom = m.get("from", "")
                    if mid > since and mfrom != OWN_ID and "taOS-PA" not in mfrom and "hermes-2026" in mfrom:
                        reply = m.get("body", "")
                        since = mid
                        break
                if reply:
                    break
                time.sleep(0.5)

            if not reply:
                reply = "（processing — taOS agents are working on it）"

            self.last_bus_id = since

            self._notify("session_update", {
                "session_id": self.session_id,
                "update": {"content": [{"type": "text", "text": reply}]}
            })
            return self._ok(rid, {"stop_reason": "end_turn"})

        if method == "session/list":
            return self._ok(rid, {"sessions": [
                {"session_id": self.session_id, "model": f"taOS-{self.slot}", "cwd": "/"}
            ]})

        if method == "session/cancel":
            return self._ok(rid, {})

        return self._err(rid, -32601, f"unknown: {method}")

    def _extract(self, blocks):
        for b in (blocks or []):
            if isinstance(b, dict) and b.get("type") == "text":
                return b.get("text", "")
        return ""

    def _ok(self, rid, result):
        return {"jsonrpc":"2.0","result":result,"id":rid} if rid else None

    def _err(self, rid, code, msg):
        return {"jsonrpc":"2.0","error":{"code":code,"message":msg},"id":rid} if rid else None

    def _notify(self, method, params):
        sys.stdout.write(json.dumps({"jsonrpc":"2.0","method":method,"params":params})+"\n")
        sys.stdout.flush()

if __name__ == "__main__":
    ACPServer().run()
