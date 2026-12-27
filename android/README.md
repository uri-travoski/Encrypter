# Encrypter Snapshots for Android

The Android app opens the offline snapshot format produced by the Encrypter
`vault` CLI. It uses Android’s file picker for source folders, destinations
and recovery kits. Android 8.0 or later and a 64-bit Arm or x86 device are
required.

## Build a test APK

Install a JDK (17 or later), Android SDK platform 36, Android SDK build-tools
36.0.0, GNU binutils for `readelf`, and `zip` on Linux. Set `ANDROID_HOME` or
`ANDROID_SDK_ROOT` to the SDK location when it is outside `/opt/android-sdk`.

Supply the existing Android PIE versions of the snapshot CLI. Each executable
must have 16 KiB-aligned ELF load segments. Build the executables from the
repository root if needed, using an installed Rust toolchain with the
`aarch64-linux-android` and `x86_64-linux-android` Rust targets and NDK r27b.

```sh
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}"
ndk="$sdk/ndk/27.1.12297006/toolchains/llvm/prebuilt/linux-x86_64/bin"
CARGO_TARGET_DIR="$PWD/android/.build/cli" \
CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$ndk/aarch64-linux-android26-clang" \
CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER="$ndk/x86_64-linux-android26-clang" \
RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384" \
cargo build --locked --release --manifest-path local/Cargo.toml \
  --target aarch64-linux-android --target x86_64-linux-android

android/build-apk.sh \
  android/.build/cli/aarch64-linux-android/release/vault \
  android/.build/cli/x86_64-linux-android/release/vault \
  android/.build/encrypter-snapshots-debug.apk

"$sdk/platform-tools/adb" install -r android/.build/encrypter-snapshots-debug.apk
"$sdk/platform-tools/adb" shell am start -n local.encrypter.snapshot/.SnapshotActivity
```

The script signs the APK with the Android debug key and verifies the signature
and package alignment. It uses `~/.android/debug.keystore` by default or the
path in `ENCRYPTER_DEBUG_KEYSTORE`. Use the same key to update an installed test
app. Use your own release signing process for distribution.

## Use the app

- **Create** takes a source folder, a destination and a separate kit folder.
  The app writes a new encrypted snapshot folder and a `.recovery-kit` file.
  Keep the recovery kit offline.
- **Verify** takes an encrypted snapshot folder and its password.
- **Restore** uses the snapshot password. **Recover** uses the offline
  recovery kit that belongs to the snapshot. Both write to a new folder.
  The app exports files only after the native engine completes verification.

Choose different destination names for repeated operations. Keep source files
unchanged during reads. The app stages files in its private cache, so the
device needs space for the selected input and staged output at the same time.
Keep the app open until it reports completion. The Android Storage Access
Framework writes directly to providers and does not offer a transactional
publish operation. An interruption or a provider that cannot delete partial
exports can leave a new incomplete folder or kit in the chosen destination.
The provider also manages the modification timestamps of exported files.

## Check for updates

On launch, Encrypter checks GitHub for the latest stable release after 24 hours
have passed since its last successful check. **Check for updates…** runs a check
on demand. For a private repository, use a fine-grained personal access token
limited to Encrypter with **Contents: Read-only**. Select **Remember this token
on this device** to save it after a successful check. Android Keystore
protects the key used to encrypt the saved token. Automatic checks use the
saved token, and **Forget saved token** removes it. You can also open GitHub
in your browser and sign in there. The app opens the fixed release page when
you choose **Open GitHub**.
