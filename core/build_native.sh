#!/bin/bash
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

echo "Building native_bridge.dylib..."

clang++ -O3 -shared -fPIC \
    -framework Foundation -framework AppKit \
    -o native_bridge.dylib native_bridge.mm

echo "Build successful! native_bridge.dylib generated."
