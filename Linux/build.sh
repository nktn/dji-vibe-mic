#!/bin/bash
# 常駐プログラムをビルドする。./build.sh [出力先]
set -euo pipefail
cd "$(dirname "$0")"
out="${1:-build/dji-vibe-mic}"
mkdir -p "$(dirname "$out")"
"${CXX:-c++}" -std=c++20 -O2 -Wall -Wextra -pthread -o "$out" src/main.cpp -ldl
