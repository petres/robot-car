#!/usr/bin/env bash
# Build the camera firmware and upload it over Wi-Fi (POST /update, see app_httpd.cpp).
# usage: camera/bin/ota.sh <ip>     e.g. camera/bin/ota.sh 192.168.123.51
set -euo pipefail
IP=${1:?usage: $0 <ip>}
CAMERA=$(cd -- "$(dirname -- "$0")/.." && pwd)
BUILD=$CAMERA/../.build/camera
FQBN=esp32:esp32:esp32:PartitionScheme=no_fs,PSRAM=enabled
TOKEN=$(sed -n 's/^#define OTA_TOKEN "\(.*\)"$/\1/p' "$CAMERA/wifi_secrets.h")
[ -n "$TOKEN" ] || { echo "no OTA_TOKEN in camera/wifi_secrets.h" >&2; exit 1; }

arduino-cli compile -b "$FQBN" --build-path "$BUILD" "$CAMERA"
echo "uploading $(stat -c %s "$BUILD/camera.ino.bin") bytes to $IP ..."
curl --fail-with-body --max-time 120 -H "X-OTA-Token: $TOKEN" \
    --data-binary @"$BUILD/camera.ino.bin" "http://$IP/update"
