#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if [[ $# -lt 2 || $# -gt 3 ]]; then
    printf 'Usage: %s {deb|rpm|appimage} {x86_64|aarch64} [output-directory]\n' "$0" >&2
    exit 2
fi
format=$1
case "$format" in
    deb|rpm|appimage) ;;
    *) printf 'Unsupported package format: %s\n' "$format" >&2; exit 2 ;;
esac
case "$2" in
    x86_64|amd64) arch=x86_64; deb_arch=amd64 ;;
    aarch64|arm64) arch=aarch64; deb_arch=arm64 ;;
    *) printf 'Unsupported Linux architecture: %s\n' "$2" >&2; exit 2 ;;
esac
case "$format" in
    deb) tool=dpkg-deb ;;
    rpm) tool=rpmbuild ;;
    appimage) tool=${APPIMAGETOOL:-appimagetool} ;;
esac
command -v "$tool" >/dev/null || { printf 'Missing packaging tool: %s\n' "$tool" >&2; exit 1; }
if [[ $format == appimage ]] && ! command -v rsvg-convert >/dev/null; then
    printf 'Missing rsvg-convert for the AppImage thumbnail.\n' >&2
    exit 1
fi
version=$(awk -F '"' '/^version = "/ { print $2; exit }' "$repo/local/Cargo.toml")
if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    printf 'Expected a numeric release version in local/Cargo.toml\n' >&2
    exit 1
fi
output=${3:-"$repo/dist"}
mkdir -p -- "$output"
output=$(cd -- "$output" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
stage="$work/Encrypter.AppDir"
app="$stage/usr/lib/encrypter"
icon=local.Encrypter.Vaults
target="$arch-unknown-linux-musl"
host=$(rustc -vV | awk '/^host: / { print $2 }')
linker="$(rustc --print sysroot)/lib/rustlib/$host/bin/rust-lld"
if [[ ! -x "$linker" ]]; then
    printf 'Rust LLD was not found in the active Rust toolchain.\n' >&2
    exit 1
fi
case "$arch" in
    x86_64) export CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER="$linker" ;;
    aarch64) export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER="$linker" ;;
esac
# The statically linked CLI is independent of the glibc version of the CI runner.
cargo build --locked --release --target "$target" --manifest-path "$repo/local/Cargo.toml" \
    --target-dir "$repo/local/target"
install -Dm755 "$repo/local/target/$target/release/vault" "$stage/usr/bin/encrypter"
install -Dm755 "$repo/packaging/encrypter-gui" "$stage/usr/bin/encrypter-gui"
for name in encrypter.py legacy_restore.py vault_backend.py cloud_backup.py release_updates.py "$icon.svg"; do
    install -Dm644 "$repo/desktop/$name" "$app/$name"
done
install -Dm644 "$repo/desktop/$icon.desktop" "$stage/usr/share/applications/$icon.desktop"
install -Dm644 "$repo/desktop/$icon.svg" "$stage/usr/share/icons/hicolor/scalable/apps/$icon.svg"

case "$format" in
    deb)
        mkdir -p -- "$stage/DEBIAN"
        cat > "$stage/DEBIAN/control" <<CONTROL
Package: encrypter
Version: $version
Architecture: $deb_arch
Section: utils
Priority: optional
Maintainer: Encrypter project
Depends: python3 (>= 3.9), python3-gi, python3-cryptography, python3-qrcode, python3-pil, gir1.2-gtk-3.0, gir1.2-secret-1, gocryptfs (>= 2.3), fuse3 | fuse
Recommends: gnome-keyring, rclone
Description: Linux encrypted folders and snapshot restore
 Encrypter creates and unlocks encrypted folders through gocryptfs.
 The package also provides the snapshot CLI and desktop restore tool.
CONTROL
        artifact="encrypter_${version}_${deb_arch}.deb"
        dpkg-deb --root-owner-group --build "$stage" "$work/$artifact"
        ;;
    rpm)
        artifact="encrypter-$version-1.$arch.rpm"
        rpmbuild -bb --target "$arch" --define "_topdir $work/rpm" \
            --define "encrypter_version $version" --define "encrypter_stage $stage" \
            "$repo/packaging/encrypter.spec"
        cp -- "$work/rpm/RPMS/$arch/$artifact" "$work/$artifact"
        ;;
    appimage)
        artifact="Encrypter-$version-$arch.AppImage"
        install -m755 "$repo/packaging/AppRun" "$stage/AppRun"
        ln -s "usr/share/applications/$icon.desktop" "$stage/$icon.desktop"
        ln -s "usr/share/icons/hicolor/scalable/apps/$icon.svg" "$stage/$icon.svg"
        rsvg-convert -w 256 -h 256 -o "$stage/$icon.png" "$stage/$icon.svg"
        ln -s "$icon.png" "$stage/.DirIcon"
        options=()
        if [[ -n ${APPIMAGE_RUNTIME_FILE:-} ]]; then
            options+=(--runtime-file "$APPIMAGE_RUNTIME_FILE")
        fi
        ARCH=$arch APPIMAGE_EXTRACT_AND_RUN=1 "$tool" "${options[@]}" "$stage" "$work/$artifact"
        chmod 755 "$work/$artifact"
        ;;
esac
mode=644
if [[ $format == appimage ]]; then
    mode=755
fi
install -m "$mode" "$work/$artifact" "$output/$artifact"
printf '%s\n' "$output/$artifact"
