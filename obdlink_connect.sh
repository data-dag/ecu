#!/bin/bash
OBDLINK_MAC="00:04:3E:89:E2:9A"

echo "=== OBDLink LX Connect ==="
sudo rfcomm release 0 2>/dev/null
sudo systemctl restart bluetooth
sleep 3

# Fixed bluetoothctl commands (no sleep)
bluetoothctl << 'EOF'
trust 00:04:3E:89:E2:9A
pair 00:04:3E:89:E2:9A
connect 00:04:3E:89:E2:9A
quit
EOF

sudo rfcomm bind 0 00:04:3E:89:E2:9A 1
ls -l /dev/rfcomm0
echo "Test: minicom -D /dev/rfcomm0 -b 38400  (ATZ)"

