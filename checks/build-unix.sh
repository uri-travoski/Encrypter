#!/bin/sh
set -eu
cd "$(dirname "$0")/../local"
toolchain="${ANDROID_NDK_HOME:-/opt/android-sdk/ndk/27.1.12297006}/toolchains/llvm/prebuilt/linux-x86_64/bin"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc
export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$toolchain/aarch64-linux-android26-clang"
export CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER="$toolchain/x86_64-linux-android26-clang"
for target in x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu aarch64-linux-android x86_64-linux-android
do
 cargo build --release --locked --target "$target"
 file "target/$target/release/vault"
done
