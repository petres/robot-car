#!/usr/bin/env bash
# Build the UNO firmware and flash it over Wi-Fi through the car's ESP32 (camera/uno_flash.h).
# The current firmware is read back into .build/ first (backup; NO_BACKUP=1 skips it: reading back
# over Wi-Fi breaks off now and then, writing has not so far).
# usage: [NO_BACKUP=1] main/bin/flash-wifi.sh <esp32 ip> [file.hex]     e.g. main/bin/flash-wifi.sh 192.168.123.52
# You press the reset button on the UNO's shield when asked; the shield switch stays on "cam".
set -euo pipefail
IP=${1:?usage: $0 <esp32 ip> [file.hex]}
HEX=${2:-}
ROOT=$(cd -- "$(dirname -- "$0")/../.." && pwd)
HTTP=${UNO_FLASH_HTTP:-http://$IP}   # overridable for tests
NET=${UNO_FLASH_NET:-$IP:102}
AVR=${AVRDUDE_DIR:-$HOME/.arduino15/packages/arduino/tools/avrdude/6.3.0-arduino17}
TOKEN=$(sed -n 's/^#define OTA_TOKEN "\(.*\)"$/\1/p' "$ROOT/camera/wifi_secrets.h")
[ -n "$TOKEN" ] || { echo "no OTA_TOKEN in camera/wifi_secrets.h" >&2; exit 1; }

if [ -z "$HEX" ]; then
    LIB=$ROOT/.build/lib
    [ -d "$LIB/FastLED-master" ] || unzip -q -d "$LIB" "$ROOT/main/addLibrary/FastLED-master.zip"
    arduino-cli compile -b arduino:avr:uno --library "$LIB/FastLED-master" --output-dir "$ROOT/.build/uno" "$ROOT/main" | tail -2
    HEX=$ROOT/.build/uno/main.ino.hex
fi
BACKUP=$ROOT/.build/uno-$IP-backup-$(date +%F-%H%M%S).hex
READ=(-U "flash:r:$BACKUP:i")
[ -n "${NO_BACKUP:-}" ] && READ=()

state() { curl -fsS --max-time 5 "$HTTP/uno-flash" | sed -n 's/.*"state":"\([a-z]*\)".*/\1/p'; }

curl -fsS --max-time 5 -X POST -H "X-OTA-Token: $TOKEN" "$HTTP/uno-flash" >/dev/null
echo ">>> press the reset button on the car's shield now (within 60 s)"
while :; do
    s=$(state)
    case $s in
        waiting) sleep 0.3 ;;
        ready) echo "bootloader answers"; break ;;
        *) echo "ESP32 says: $s" >&2; exit 1 ;;
    esac
done

if ! "$AVR/bin/avrdude" -C "$AVR/etc/avrdude.conf" -p atmega328p -c arduino -P "net:$NET" \
    "${READ[@]}" -U "flash:w:$HEX:i"; then
    sleep 1
    echo "avrdude failed; ESP32 trace: $(curl -fsS --max-time 5 "$HTTP/uno-flash")" >&2
    exit 1
fi
[ -n "${NO_BACKUP:-}" ] || echo "old firmware saved in $BACKUP"
sleep 1
echo "ESP32: $(state)"
