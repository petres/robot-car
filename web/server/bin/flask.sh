#!/usr/bin/env bash

BASE_FOLDER=`dirname -- "$0"`/..;
cd $BASE_FOLDER

# venv on the server (bin/venv.sh); in development pixi provides the environment
[ -f venv/bin/activate ] && . venv/bin/activate
flask --app api --debug run -h 127.0.0.1 -p 8888
