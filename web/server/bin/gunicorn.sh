#!/usr/bin/env bash

BASE_FOLDER=`dirname -- "$0"`/..;
cd $BASE_FOLDER

# venv on the server (bin/venv.sh); in development pixi provides the environment
[ -f venv/bin/activate ] && . venv/bin/activate
# one worker: the car connection and the dead-man state live in this process
gunicorn --workers 1 --threads 16 "api:app" --timeout 0 --bind 127.0.0.1:8888

