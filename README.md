# Encrypter 1.0.0

Encrypter opens an encrypted folder as a local virtual drive on Linux. The desktop app uses GTK 3, FUSE and gocryptfs. Each write to the drive is encrypted immediately. Locking unmounts the drive. Only use test copies until the app has had an independent review.

## Using the desktop app

1. Choose **New vault** and select the parent folder. The vault folder name is visible outside the vault. Choose a strong, unique password and a recovery ID containing @. The ID can be any text containing that character.
2. Scan the QR code or copy the manual key into a time-based authenticator. Confirm the current six-digit code. Keep the key private. A clipboard manager can retain it even after the app clears its own selection.
3. Choose **Unlock** and **Reveal in Files**. Copy files or folders into the drive. Copies outside the drive stay where they are. Close files and click **Lock** when finished.
4. For large files, **Import file** streams data into the vault root and checks the decrypted copy against the source digest before publishing. **Verify imported files** compares against the saved size and SHA-256 checksum. This covers files with intact import records, and reports later edits, moves or deletions. Direct file-manager copies have no import records.

## Using an externally synced folder on Linux

Use an external sync client that keeps a complete local copy of the encrypted vault on each device. This workflow applies to the Linux mounted vault. Windows and Android open the separate Rust snapshot format.

1. Put the entire encrypted vault folder in the synced location. Include `vault.json`, the full `ciphertext/` tree, and every file within it. Sync this encrypted folder only. Keep the unlocked plaintext mount and any plaintext working copies outside synced locations.
2. With the vault locked, wait for the sync client to finish downloading every file. Use its offline option if it otherwise leaves placeholders. Open the local folder with **Open vault** on the second Linux device. Use the vault password there.
3. Pause sync before unlocking for edits. Use one writer at a time and keep the vault locked on other devices. Close files and click **Lock** before resuming sync. Wait for the encrypted upload and the next device’s full download to finish before unlocking there.
4. Keep the vault locked if files are missing, sync is incomplete, or the client reports conflicts. Check that the encrypted tree is complete before trying again. Keep a separate backup you can restore if sync propagates a deletion or conflict.

Use a single sync provider for each live vault tree, including across devices. Test the provider and local filesystem with disposable data first. Encrypted names are case-sensitive, and the sync client can reject or alter long names and deep paths. Keep the entire tree, including the files gocryptfs uses to represent long names.

## Security boundaries

The desktop app uses scrypt and AES-256-GCM to protect a random filesystem password. The encrypted password and recovery envelopes in vault.json permit offline testing of password guesses. The recovery ID and TOTP protect the local reset operation. The desktop keyring contains the recovery key and authenticator seed. Anyone who can read those secrets may gain vault access. Password reset requires this device's keyring and local recovery state. Keep the password for other devices.

File contents and names are encrypted. Directory structure, sizes and timestamps can be visible. The app cannot prevent deletion or rollback by a storage provider. A damaged directory IV or key file may affect multiple items. There is no post-quantum device exchange or independent security certification in this build.

## Packages and compatibility

The Linux desktop packages target x86-64 and ARM64. Windows and Android support the Rust snapshot format through separate graphical clients and console builds. Windows packages have a per-user installer and Start Menu shortcut. The universal Android APK uses a test signature that can change across builds. The mounted drive and device recovery workflow is Linux-only. The earlier snapshots use a separate storage format. On Linux, go to **Backups & Restore → Local → Open snapshot tools** to verify or restore a Rust snapshot. The Rust recovery service prototype in the repository root is separate from desktop keyring recovery.

## Snapshot commands

On this PC, the user-local executable is `encrypter` in both the host and devbox. Substitute `encrypter` for `local/target/release/vault` in the examples below. The compiled binary still uses `vault` in its usage message.

Build with `cargo build --locked --release --manifest-path local/Cargo.toml`. Use three distinct paths. The source must be an existing, stable, regular directory. The encrypted vault and kit destinations must be new. Keep the standalone kit private and away from the vault. Anyone with the kit and snapshot can read the files.

```sh
local/target/release/vault create ./example-files ./snapshot ./offline-kit
local/target/release/vault verify ./snapshot
local/target/release/vault restore ./snapshot ./restored
local/target/release/vault recover ./snapshot ./recovered ./offline-kit
```

Use only fresh destinations on a filesystem you control. During recovery, inspect the exit status before trusting the result. A partial restore can contain healthy files and still report failure. Keep the originals. This snapshot tool has no automatic sync, updates, mounts or cloud credentials. See [format notes](FORMAT.md).

## Verification

Run the recovery tests with Rust and Cargo. The additional QR check requires rsvg-convert and Python with Pillow and zxing-cpp. The platform check requires the corresponding Rust targets.

```sh
cargo test --locked
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked --test scan -- --ignored
checks/platforms.sh
python3 checks/roundtrip.py local/target/release/vault
```

## Recovery trust boundary

See [service notes](SERVICE.md) and the [project roadmap](vault-plan.md). The ID is a vault-scoped label. It can be a single @. The authenticator is the only factor. An independently trusted service must supply time, protect seeds, throttle guesses, and coordinate pending requests. A paired authenticator alone cannot decrypt a snapshot. A local password reset using only a public label and a six-digit code would expose stored files to offline guessing.

Test secrets in the code are public fixtures. Use a separate authenticator profile for testing. No real recovery secrets are included.

## Current limits

- Use a stable input tree on a trusted machine. Supported items are regular files and directories, up to 100,000 entries. Paths must be portable UTF-8, at most 4,096 bytes, with components up to 255 bytes. Symlinks and case collisions fail capture. Full Unicode normalization and Windows path compatibility need device testing.
- Names, relative paths, item types, file lengths and modification times are encrypted in records. File sizes remain inferable from ciphertext lengths. Object counts, roles and creation times are visible. The root name, ACLs, ownership, extended attributes, hard-link relationships and empty space are outside this format. Directory modification times are restored on Unix.
- Creation verifies staged data and both unlock methods before publishing. The detached kit is published first. Interruption may leave a kit without a snapshot. An interrupted restore may leave partial output or temporary plaintext. Always use private local paths and check exit status. On Windows the parent directory must have private permissions.
- Verify checks the password envelope, redundant copies, inventory, metadata and encrypted data. Only a kit restore tests the actual detached kit. Verify cannot detect identical damage limited to both copies of the kit envelope. Restore can tolerate one bad redundant copy even if verify reports a problem. With no valid inventory the program attempts salvage and reports failure because completeness is unknown.
- The snapshots are immutable. Each create uses new keys and an independent kit. Never upload the kit or plaintext alongside the snapshot. Use disposable fixtures only until audit and device testing are complete.

## Additional tests and builds

Run `python3 checks/damage.py local/target/release/vault` for corruption and salvage tests. The independent envelope test `python3 checks/headers.py local/target/release/vault` needs Python cryptography and argon2-cffi. The legacy cross-build scripts in `checks/` build the snapshot CLI for Linux, Windows and Android. For guided builds of the snapshot GUIs, see the [Windows installer](windows/README.md) and [Android test APK](android/README.md). The writable mounted vault and rclone backup UI are part of the [Linux desktop app](packaging/README.md). See the [verification report](TESTING.md) for the platforms and operations tested.

## Google Drive and OneDrive backups

Connect an account through `rclone config` on the Linux desktop and select a Drive or OneDrive remote. Lock the vault and go to **Backups & Restore → Cloud**. Choose the vault, select **Back up selected vault…**, then select the remote. Use **Restore backup…** on the same page to retrieve a completed backup into a new folder. These on-demand copies are separate from external folder sync. Each backup uploads the entire encrypted vault and reads it back to verify the transfer. Allow room for another copy in the local cache and two copies during restore. The provider can delete or replace remote objects. Retain independent backups.

## Release builds

GitHub Actions tests the Rust packages and builds Linux desktop DEB, RPM and AppImage packages, Windows snapshot GUI installer ZIPs, Windows and Android snapshot CLI archives, and a universal Android snapshot test APK. Linux and Windows packages target x86-64 and ARM64. Tagged builds publish to the private repository after all required assets pass checks. Compare downloads with `SHA256SUMS`. The AppImage uses the host desktop libraries and gocryptfs. The Android APK uses a test signing key.

## Updates

Encrypter checks GitHub Releases at startup when a day has passed since the last successful check. On Linux, use **Settings → Check for updates** for a manual check. Windows and Android have a **Check for updates** button. Confirming a newer stable version opens the GitHub download page. Choose the package for your operating system and processor there.

This repository is private. Sign in to GitHub in the browser with an account that has access. For automatic checks, Linux and Windows can use an authenticated GitHub CLI. Linux also supports a fine-grained token through **Settings → GitHub update token…**. Limit the token to this repository with read-only Contents permission. Android offers a token field in its update dialog. Keep GitHub credentials separate from your vault password and authenticator key.
