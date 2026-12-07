#!/bin/bash
# Builds and runs the UNO firmware tests on the PC (fake hardware in stubs/).
set -e
cd "$(dirname "$0")"
OUT=../../.build/uno-test
mkdir -p "$OUT"
g++ -std=c++17 -Wall -Wextra -Wno-unused-parameter -I stubs -x c++ ../motors.cpp ../gyro.cpp ../sonar.cpp host_test.cpp -o "$OUT/host_test"
"$OUT/host_test"
