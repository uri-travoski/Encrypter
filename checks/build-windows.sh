#!/bin/bash
set -eu
cd "$(dirname "$0")/../local"
export PATH="/usr/lib/llvm-19/bin:$PATH"
export ZIG="${ZIG:-$(pwd)/../target/windows-build/ziglang/zig}"
for arch in x86_64 aarch64
do
 target="$arch-pc-windows-gnullvm"
 export ZIG_TARGET="$arch-windows-gnu"
 cargo build --release --locked --target "$target" --config "target.$target.linker=\"$(pwd)/../checks/windows-link.sh\""
 file "target/$target/release/vault.exe"
done
