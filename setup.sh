#!/bin/bash
# taOS Rabbit R1 Bridge — LXC setup script
# Runs once at LXC provisioning. Rabbit agent detects CLIs in PATH on its 10-min cron.

set -e

INSTALL_DIR=/opt/taos-rabbit-bridge
CONFIG_DIR=/home/jay/.taos-rabbit-bridge
GATEWAY_URL="https://raw.githubusercontent.com/jaylfc/taos-rabbit-shim/main/acp_gateway.py"

echo "=== install rabbit agent ==="
curl -fsSL https://agent.rabbit.tech/install.sh | bash

echo "=== install ACP gateway ==="
sudo mkdir -p "$INSTALL_DIR"
sudo curl -fsSL "$GATEWAY_URL" -o "$INSTALL_DIR/acp_gateway.py"
sudo chmod +x "$INSTALL_DIR/acp_gateway.py"

echo "=== create symlinks ==="
for name in hermes claude openclaw; do
    sudo ln -sf "$INSTALL_DIR/acp_gateway.py" "/usr/local/bin/$name"
done

echo "=== config ==="
mkdir -p "$CONFIG_DIR"
cat > "$CONFIG_DIR/config.json" <<'EOF'
{"slots":{"hermes":"taOS-PA","claude":"taOS-dev","openclaw":"taOS-PA"}}
EOF

echo "=== verify ==="
which hermes claude openclaw
echo "=== done ==="
echo "R1 slots: Slot1(Hermes)→PA, Slot2(Claude)→dev, Slot3(OpenClaw)→PA"
echo "Config: $CONFIG_DIR/config.json"
