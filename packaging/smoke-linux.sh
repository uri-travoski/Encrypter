#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    printf 'Usage: %s PACKAGE.{deb,rpm,AppImage}\n' "$0" >&2
    exit 2
fi
artifact=$(realpath -- "$1")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
tree="$work/package"
mkdir -- "$tree"
icon=local.Encrypter.Vaults
case "$artifact" in
    *.deb)
        case $(dpkg-deb -f "$artifact" Architecture) in
            amd64) arch=x86_64 ;;
            arm64) arch=aarch64 ;;
            *) printf 'Unexpected Debian architecture.\n' >&2; exit 1 ;;
        esac
        version=$(dpkg-deb -f "$artifact" Version)
        dpkg-deb -x "$artifact" "$tree"
        ;;
    *.rpm)
        arch=$(rpm -qp --qf '%{ARCH}' "$artifact")
        version=$(rpm -qp --qf '%{VERSION}' "$artifact")
        if command -v rpm2archive >/dev/null; then
            rpm2archive -n - < "$artifact" | tar -xf - -C "$tree"
        else
            rpm2cpio "$artifact" | (cd -- "$tree" && cpio -idm --quiet)
        fi
        ;;
    *.AppImage)
        name=$(basename -- "$artifact")
        if [[ $name =~ ^Encrypter-([0-9]+\.[0-9]+\.[0-9]+)-(x86_64|aarch64)\.AppImage$ ]]; then
            version=${BASH_REMATCH[1]}
            arch=${BASH_REMATCH[2]}
        else
            printf 'Unexpected AppImage filename.\n' >&2
            exit 1
        fi
        # Type 2 AppImages append SquashFS after the ELF runtime.
        offset=$(python3 - "$artifact" "$arch" <<'PY'
import struct
import sys

package, arch = sys.argv[1:]
with open(package, "rb") as image:
    header = image.read(64)
    assert header[:6] == b"\x7fELF\x02\x01" and header[8:11] == b"AI\x02", "invalid AppImage header"
    assert struct.unpack_from("<H", header, 18)[0] == {"x86_64": 62, "aarch64": 183}[arch]
    offset = struct.unpack_from("<Q", header, 40)[0]
    entry_size, entry_count = struct.unpack_from("<HH", header, 58)
    offset += entry_size * entry_count
    image.seek(offset)
    assert image.read(4) == b"hsqs", "missing AppImage SquashFS"
    print(offset)
PY
)
        unsquashfs -no-progress -processors 1 -o "$offset" -d "$tree" "$artifact" >/dev/null
        test -x "$tree/AppRun"
        test -f "$tree/$icon.desktop"
        python3 - "$tree/.DirIcon" <<'PY'
from pathlib import Path
import sys

assert Path(sys.argv[1]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), "invalid AppImage thumbnail"
PY
        ;;
    *) printf 'Unknown package extension.\n' >&2; exit 2 ;;
esac

cli="$tree/usr/bin/encrypter"
gui="$tree/usr/bin/encrypter-gui"
apps="$tree/usr/lib/encrypter"
desktop="$tree/usr/share/applications/$icon.desktop"
test -x "$cli"
test -x "$gui"
for name in encrypter.py legacy_restore.py vault_backend.py cloud_backup.py release_updates.py "$icon.svg"; do
    test -f "$apps/$name"
done
test -f "$tree/usr/share/icons/hicolor/scalable/apps/$icon.svg"
grep -qx 'Exec=encrypter-gui' "$desktop"
grep -qx "Icon=$icon" "$desktop"
grep -qx "StartupWMClass=$icon" "$desktop"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$desktop"
fi
bash -n "$gui"
python3 -m compileall -q "$apps"
python3 - "$cli" "$arch" <<'PY'
import struct
import sys

cli, arch = sys.argv[1:]
with open(cli, "rb") as program:
    header = program.read(64)
    assert header[:6] == b"\x7fELF\x02\x01", "not a little-endian 64-bit ELF"
    assert struct.unpack_from("<H", header, 18)[0] == {"x86_64": 62, "aarch64": 183}[arch], "wrong ELF architecture"
    offset = struct.unpack_from("<Q", header, 32)[0]
    entry_size, entry_count = struct.unpack_from("<HH", header, 54)
    for index in range(entry_count):
        program.seek(offset + entry_size * index)
        assert struct.unpack("<I", program.read(4))[0] != 3, "CLI is dynamically linked"
PY
if [[ $(uname -m) == "$arch" ]]; then
    if [[ $artifact == *.AppImage ]]; then
        [[ $("$tree/AppRun" --snapshot-cli --version) == "encrypter $version" ]]
    else
        [[ $("$cli" --version) == "encrypter $version" ]]
    fi
    if "$cli" >"$work/cli.log" 2>&1; then
        printf 'Expected the CLI to print usage and exit nonzero without arguments.\n' >&2
        exit 1
    fi
    grep -q 'usage:' "$work/cli.log"
fi
printf 'Verified package structure, launchers and %s CLI in %s\n' "$arch" "$(basename -- "$artifact")"
