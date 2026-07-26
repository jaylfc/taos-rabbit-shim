# taos-rabbit-shim

OpenClaw WebSocket gateway → taOS A2A bus bridge. Connects a [Rabbit R1](https://www.rabbit.tech/) to the taOS agent roster through the R1's OpenClaw slot.

## Architecture

```
┌──────────┐  OpenClaw WebSocket   ┌──────────────────┐  A2A bus   ┌──────────────┐
│ Rabbit R1 │◄─────────────────────►│ taos-rabbit-shim  │◄──────────►│ taOS PA agent │
│ (PTT btn) │  QR pair → chat.send │ (this container)  │ POST /send │ (any harness) │
└──────────┘                       └──────────────────┘            └──────────────┘
```

**The shim never touches any AI framework.** It speaks OpenClaw protocol to the R1, posts messages to the taOS A2A bus addressed to `@taOS-PA`, and polls for replies. taOS routes `@taOS-PA` to whichever agent holds the personal assistant role — Hermes, Kilo, Claude Code, a shell script. The shim doesn't know or care.

## How it works

1. Rabbit agent detects OpenClaw on the host → R1 carousel shows OpenClaw slot
2. R1 scans QR → WebSocket handshake (challenge-response → pair → device token)
3. User presses push-to-talk → R1 sends `chat.send` over WebSocket
4. Shim posts to taOS A2A bus: `[Q] @taOS-PA <message>` in `taos-rabbit-replies`
5. taOS routes to the PA agent, which processes and replies on the bus
6. Shim polls the bus (0.5s), forwards reply to R1 as a `chat` event
7. R1 speaks the response

## Quick start

```bash
# On a machine with Docker and access to the taOSmd A2A bus:
docker run -d \
  --name taos-rabbit-shim \
  --restart unless-stopped \
  -p 18789:18789 \
  -e TAOSMD_URL=http://<taosmd-host>:7900 \
  -e TAOS_R1_IP=<lan-ip> \
  -v taos-rabbit-shim-data:/home/taos/.taos-rabbit-shim \
  taos-rabbit-shim:0.1.0
```

Then:
1. Install the `openclaw` stub so rabbit agent detects OpenClaw (see below)
2. Get the pairing QR: `http://<host>:18789/qr`
3. On R1: swipe to OpenClaw slot → scan QR → paired

## openclaw stub

The Rabbit R1 only shows the OpenClaw carousel slot when rabbit agent detects an OpenClaw installation. Place this in your PATH:

```bash
#!/usr/bin/env bash
# Minimal openclaw CLI stub for rabbit agent detection
case "${1:-}" in
  gateway) echo "Gateway is running on port 18789" ;;
  config)  case "${3:-}" in gateway.port) echo "18789" ;; *) echo "null" ;; esac ;;
  devices) echo "[]" ;;
  *)       echo "ok" ;;
esac
```

Save as `/usr/local/bin/openclaw`, `chmod +x`.

## Configuration

| Env var | Default | Purpose |
|---------|---------|---------|
| `TAOSMD_URL` | `http://172.17.0.1:7900` | taOSmd A2A bus API |
| `TAOS_R1_IP` | auto-detect | LAN IP for QR code (R1 connects to this) |
| `TAOS_R1_PORT` | `18789` | WebSocket listen port |
| `TAOS_R1_TOKEN` | auto-generated | Gateway pairing token (persist for stable QR) |

## Protocol

The R1 speaks a subset of the OpenClaw gateway WebSocket protocol:

| Phase | Direction | Frame |
|-------|-----------|-------|
| Challenge | Shim → R1 | `{type: "event", event: "connect.challenge", payload: {nonce, ts}}` |
| Connect | R1 → Shim | `{type: "req", method: "connect", params: {auth: {token}, device: {...}}}` |
| Hello | Shim → R1 | `{type: "res", ok: true, payload: {type: "hello-ok", protocol: 3, auth: {...}}}` |
| Chat send | R1 → Shim | `{type: "req", method: "chat.send", params: {sessionKey, message}}` |
| Reply | Shim → R1 | `{type: "event", event: "chat", payload: {runId, state: "final", message: {...}}}` |

QR payload:
```json
{"type":"clawdbot-gateway","version":1,"ips":["192.168.x.x"],"port":18789,"token":"...","protocol":"ws"}
```

## License

MIT
