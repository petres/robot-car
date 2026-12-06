#!/usr/bin/env bash
# Browser test: fake car + backend (:18888) + frontend dev server (:18000) + headless Chrome.
# Own ports, so it runs next to a dev setup (pixi run front/back) on 8000/8888.
# usage (from web/): pixi run test-ui
set -u
TESTS=$(cd -- "$(dirname -- "$0")" && pwd)
WEB=$(dirname -- "$TESTS")
WORK=$TESTS/.work
mkdir -p "$WORK"
rm -rf "$WORK/chrome-profile" "$WORK/robot-car.log"

for p in 18000 18888 9333 18100 18180 18181; do
    if ss -ltn | grep -q ":$p "; then echo "port $p is in use" >&2; exit 2; fi
done

cat > "$WORK/config.json" <<EOF
{"host": "127.0.0.1", "api": {"port": 18100},
 "stream": {"port": 18181, "path": "stream", "control_port": 18180, "rotate180": true},
 "car": {"width_cm": 16, "camera_height_cm": 2, "camera_horizon": 0.625},
 "deadman_ms": 1000, "log_dir": "$WORK", "log_level": "INFO"}
EOF

PIDS=()
cleanup() {
    # each service runs in its own process group (setsid), so children like webpack go too
    for pid in "${PIDS[@]}"; do kill -- "-$pid" 2>/dev/null; done
    pkill -f -- "--user-data-dir=$WORK/chrome-profile" 2>/dev/null
}
trap cleanup EXIT

setsid python "$TESTS/fakecar.py" 18100 18181 18180 > "$WORK/fake-ui.log" 2>&1 & PIDS+=($!)
(cd "$WEB/server" && ROBOT_CAR_CONFIG=$WORK/config.json exec setsid python -m flask --app api run -p 18888) > "$WORK/server-ui.out" 2>&1 & PIDS+=($!)
(cd "$WEB/client" && DEV_PORT=18000 API_PORT=18888 exec setsid npx webpack serve --config build/dev.js --no-open) > "$WORK/dev.out" 2>&1 & PIDS+=($!)

for _ in $(seq 60); do
    curl -s -o /dev/null localhost:18000/ && curl -s -o /dev/null localhost:18888/status && break
    sleep 1
done

APP=http://localhost:18000 node "$TESTS/test_ui.mjs" "$WORK/fake-ui.log"
