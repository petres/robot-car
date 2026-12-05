## Hardware Settings

Board: ESP32 Dev Module

Partition Scheme: No FS 4MB (2MB APP x2) (`PartitionScheme=no_fs`, two app slots for updates over Wi-Fi)

PSRAM: enabled


## Flashing

`wifi_secrets.h` (git-ignored, template `wifi_secrets.example.h`): Wi-Fi SSID and password,
`OTA_TOKEN` for updates over Wi-Fi.

First time / partition change, over USB (the board's USB-C has no CC resistors: use a
USB-A-to-C data cable; auto-reset works, no buttons needed):

```bash
arduino-cli compile -u -b esp32:esp32:esp32:PartitionScheme=no_fs,PSRAM=enabled -p /dev/ttyUSB0 camera
```

Afterwards over Wi-Fi (`POST /update` on port 80; stops the car, writes the other app slot,
restarts):

```bash
camera/bin/ota.sh 192.168.123.51
```

`GET /status` (port 80) also reports `camera_ok`, `reset_reason` (`brownout` = supply voltage dropped,
typically motor current peaks), `uptime_s`, `rssi` and `tx_power_dbm`. Without a working camera
(loose ribbon cable) the board still joins the Wi-Fi, so driving, updates and UNO flashing keep working.

The relay (port 100) serves one client at a time; a message longer than 256 bytes is dropped, and
the loop pauses 1 ms when there is nothing to pass on (less current than spinning). Wi-Fi TX power is
13 dBm (`WIFI_TX_POWER` in `CameraWebServer_AP.cpp`) instead of the maximum 19.5 dBm, which
lowers the board's current peaks; the AP is close enough for that.

Any ESP32 app image can be uploaded this way, e.g. an ESPHome build (its `firmware.ota.bin`) to
move the board to ESPHome.
