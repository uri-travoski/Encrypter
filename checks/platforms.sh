#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
for target in x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu x86_64-pc-windows-msvc aarch64-pc-windows-msvc x86_64-linux-android aarch64-linux-android
do
  echo "Checking client library for $target"
  cargo check --locked --no-default-features --lib --target "$target"
  cargo check --locked --manifest-path local/Cargo.toml --target "$target"
done
