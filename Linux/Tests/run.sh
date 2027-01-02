#!/bin/bash
# ビルドして、すべてのテストを実行する。liblc3 が別の場所にあるときは LIBLC3=/path/to/liblc3.so を付ける。
set -euo pipefail
cd "$(dirname "$0")/.."
./build.sh
"${CXX:-c++}" -std=c++20 -O1 -Wall -Wextra -pthread -o build/core Tests/core.cpp -ldl
./build/core "$PWD/plugin/Beat.js"
python3 Tests/test_service.py "$@"
