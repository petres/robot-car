#!/usr/bin/env bash
# Deploy the web app to pepi: copy web/ to apps.pepi:~/docker/robot-car, build the image there,
# (re)start one container per car (deploy/compose.yml). The Caddy site (deploy/caddy) is set up
# separately by an admin.
set -euo pipefail
WEB=$(cd -- "$(dirname -- "$0")/.." && pwd)
HOST=${DEPLOY_HOST:-apps.pepi}
DIR=${DEPLOY_DIR:-docker/robot-car}

rsync -a --delete \
    --exclude '/.pixi/' --exclude '/client/node_modules/' --exclude '/client/dist/' \
    --exclude '/tests/.work/' --exclude '/server/instance/' --exclude '__pycache__/' \
    "$WEB/" "$HOST:$DIR/"
ssh "$HOST" "cd $DIR/deploy && docker compose up -d --build --remove-orphans && docker image prune -f >/dev/null && docker compose ps"
