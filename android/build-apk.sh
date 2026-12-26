#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 ARM64_VAULT X86_64_VAULT OUTPUT.apk" >&2
    exit 2
fi

app="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
arm64="$(realpath -- "$1")"
x86="$(realpath -- "$2")"
output="$(realpath -ms -- "$3")"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}"
tools="$sdk/build-tools/36.0.0"
platform="$sdk/platforms/android-36/android.jar"
debug_key="${ENCRYPTER_DEBUG_KEYSTORE:-$HOME/.android/debug.keystore}"

for tool in "$tools/aapt2" "$tools/d8" "$tools/zipalign" "$tools/apksigner" javac keytool readelf zip; do
    if ! command -v "$tool" >/dev/null; then
        echo "Required build tool is unavailable: $tool" >&2
        exit 1
    fi
done
if [[ ! -f "$platform" ]]; then
    echo "Android API 36 platform is unavailable: $platform" >&2
    exit 1
fi
if [[ -e "$output" || -L "$output" ]]; then
    echo "Choose a fresh APK output path: $output" >&2
    exit 1
fi

check_vault() {
    local file="$1" machine="$2" headers segments
    [[ -f "$file" ]] || { echo "Missing vault executable: $file" >&2; exit 1; }
    headers="$(LC_ALL=C readelf -hW "$file")"
    segments="$(LC_ALL=C readelf -lW "$file")"
    if ! grep -Eq "Machine:[[:space:]]+$machine$" <<<"$headers" ||
       ! grep -Eq 'Class:[[:space:]]+ELF64' <<<"$headers" ||
       ! grep -Eq 'Type:[[:space:]]+DYN' <<<"$headers" ||
       ! grep -Fq 'Requesting program interpreter: /system/bin/linker64' <<<"$segments"; then
        echo "Expected an Android 64-bit PIE for $machine: $file" >&2
        exit 1
    fi
    local align
    while IFS= read -r align; do
        if (( align < 0x4000 )); then
            echo "Rebuild $file with -C link-arg=-Wl,-z,max-page-size=16384 for 16 KiB Android devices." >&2
            exit 1
        fi
    done < <(awk '$1 == "LOAD" {print $NF}' <<<"$segments")
}

check_vault "$arm64" AArch64
check_vault "$x86" 'Advanced Micro Devices X86-64'

temp="$(mktemp -d)"
trap 'rm -rf -- "$temp"' EXIT
mkdir -p -- "$temp/classes" "$temp/dex" "$temp/lib/arm64-v8a" "$temp/lib/x86_64" "$(dirname -- "$output")"

"$tools/aapt2" compile --dir "$app/res" -o "$temp/resources.zip"
"$tools/aapt2" link -I "$platform" --manifest "$app/AndroidManifest.xml" \
    -o "$temp/unsigned.apk" "$temp/resources.zip"
mapfile -d '' sources < <(find "$app/src" -name '*.java' -print0)
javac -encoding UTF-8 --release 8 -cp "$platform" -d "$temp/classes" "${sources[@]}"
mapfile -d '' classes < <(find "$temp/classes" -name '*.class' -print0)
"$tools/d8" --min-api 26 --lib "$platform" --output "$temp/dex" "${classes[@]}"
cp -- "$arm64" "$temp/lib/arm64-v8a/libvault.so"
cp -- "$x86" "$temp/lib/x86_64/libvault.so"
(
    cd "$temp/dex"
    zip -q -0 "$temp/unsigned.apk" classes.dex
)
(
    cd "$temp"
    zip -q -0 unsigned.apk lib/arm64-v8a/libvault.so lib/x86_64/libvault.so
)

mkdir -p -- "$(dirname -- "$debug_key")"
if [[ ! -e "$debug_key" ]]; then
    (umask 077; keytool -genkeypair -keystore "$debug_key" -storepass android -keypass android \
        -alias androiddebugkey -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 \
        -validity 10000)
fi
"$tools/zipalign" -P 16 -f 4 "$temp/unsigned.apk" "$temp/aligned.apk"
"$tools/apksigner" sign --ks "$debug_key" --ks-key-alias androiddebugkey \
    --ks-pass pass:android --key-pass pass:android --v4-signing-enabled false \
    --out "$temp/signed.apk" "$temp/aligned.apk"
"$tools/apksigner" verify --verbose "$temp/signed.apk"
"$tools/zipalign" -c -P 16 4 "$temp/signed.apk"
if ! (set -o noclobber; cat "$temp/signed.apk" > "$output"); then
    echo "Could not write a fresh output APK: $output" >&2
    exit 1
fi
echo "$output"
