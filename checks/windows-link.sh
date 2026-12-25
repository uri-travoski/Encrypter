#!/bin/bash
set -eu
args=()
for arg in "$@"; do
 case "$arg" in
  -nolibc|-lmsvcrt|--unwindlib=none) ;;
  *) args+=("$arg");;
 esac
done
exec "$ZIG" cc -target "$ZIG_TARGET" "${args[@]}"
