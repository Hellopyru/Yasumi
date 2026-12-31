#!/bin/bash
set -euo pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

clang++ -O3 -std=c++17 -fobjc-arc \
    -framework Cocoa -framework WebKit \
    -o YasumiGUI main.mm

echo "Built gui_cpp/YasumiGUI successfully."
