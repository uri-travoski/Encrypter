# Development verification and roadmap

The project has two storage implementations. The portable Rust snapshot format creates immutable snapshots and offline kits. The Linux desktop app uses gocryptfs to mount a separate writable encrypted folder and can back it up through rclone. The Rust recovery verifier is a service prototype. Linux device recovery uses the local Secret Service keyring.

## Verified so far

- The Rust recovery suite passed 21 tests, plus a separate SVG QR decode with librsvg and ZXing. The concurrency test gave exactly one pending request to 32 simultaneous attempts. Restart, cancellation, generation changes, durable cooldown, rollback and storage failure were exercised. Interruption between advancing the trusted checkpoint and committing SQLite requires reconciliation.
- Synthetic Rust snapshot checks exercised independent password and kit unlock, redundant headers, wrong credentials, Unicode paths, empty files and directories, and multi-chunk files. Verification caught corrupt records, swapped objects, trailing data and missing inventory. Restore salvaged healthy objects and reported failure when the snapshot was incomplete.
- Linux desktop checks exercised mount, write, read after lock and reopen, busy unmount and termination of the parent process. Real gocryptfs imports of 5 GiB and 20 GiB passed readback verification. Later checks caught truncation. Cancellation, a changing source and reviewed cleanup were exercised. GTK QR display and the manual setup key were tested.
- An isolated external sync test used two independent Linux app states, real gocryptfs and a local rclone destination. Device A locked and synced the complete encrypted tree to the local remote. Device B downloaded the tree before unlocking, then made changes and repeated the locked handoff back to A. The test covered a 32 MiB random file, a 213-character filename, a rename, a deletion and a new file. The app rejected a downloaded tree missing the root `ciphertext/gocryptfs.diriv` and reopened it after a complete sync. This exercised one writer at a time. No live provider accounts were used.
- Cloud backup tests use rclone's isolated local backend for upload, readback and restore. They include source changes, missing completion markers, archive damage and unsafe paths. A two-remote local fixture restored independently from either remote after a backup revision was lost on one. The supervisor also restored an encrypted archive with fresh local app state, remounted it with gocryptfs, and verified a Unicode filename and 4 MiB file. The app recognizes Google Drive and OneDrive remotes. Live provider behavior has yet to be exercised.
- The hosted build passed the Rust and Python checks, Linux DEB/RPM/AppImage package checks on both architectures, native Windows CLI and WinForms round-trip checks on x86-64 and ARM64, and the two Android CLI builds plus universal test APK inspection. A synthetic snapshot round trip was also exercised on an Android x86-64 emulator. [GitHub Actions run](https://github.com/uri-travoski/Encrypter/actions/runs/51890496292)

## Status against the 18-step plan

| Step | Current implementation and remaining gate |
| --- | --- |
| 01 Recovery ID | Exact UTF-8 ID validation and redacted diagnostics pass unit tests. |
| 02 TOTP matching | Six-digit test vectors, malformed inputs, adjacent-window bounds and matched steps are covered. |
| 03 Recovery policy model | The in-memory model covers enrollment, exact matching, replay, cooldown and vault scoping. |
| 04 Durable verification | SQLite prototype covers transactional pending requests, concurrent workers, restart and interruption with simulated trusted dependencies. Deployment still needs a real external checkpoint and protected secret provider. |
| 05 Authenticator enrollment | Opaque enrollment labels, QR and manual keys, confirmation, cancellation and rotation are implemented and tested with synthetic codes and QR decoding. A complete physical-authenticator and lost-phone matrix remains open. |
| 06 Vault format | [Format notes](FORMAT.md) specify the experimental Rust snapshot format. Independent envelope checks exist. A stable interchange specification, frozen test vectors and independent review remain open. |
| 07 Local keys and offline kit | Password and kit unlock are independently checked in synthetic snapshots. Single-header damage falls back to the other copy. |
| 08 File and metadata storage | Synthetic trees round-trip and corruption tests demonstrate isolated salvage for the snapshot format. |
| 09 Durable saves and local browser | Immutable snapshot publication, readback and salvage are implemented. Linux provides a writable mount and verified import. The planned mutable catalog, interrupted draft recovery and crash-at-every-phase save suite remain open. |
| 10 Managed key recovery | Linux supports device-local keyring recovery. The Rust verifier stops at a pending result. Reviewed escrow, cross-device key transport and revocation tests remain open. |
| 11 Offline change history | Cross-device revision histories, conflicts and deletion ordering remain open. |
| 12 Google Drive | Manual encrypted archive backups can use a configured rclone Drive remote. Native incremental sync and live quota, outage and restore tests remain open. |
| 13 OneDrive | Manual archive backups can use a configured rclone OneDrive remote. Native delta and session handling and live provider tests remain open. |
| 14 Dual-cloud reconciliation | Two isolated local rclone remotes supported independent restores after one lost a backup revision. Live dual-provider outage tests and automatic reconciliation remain open. |
| 15 Platform clients | Linux has a vault GUI and mount. Windows and Android have snapshot GUIs. Build checks cover x86-64 and ARM64. Physical-device acceptance, selective sync and background integration remain open. |
| 16 Backup and repair | Tested synthetic restore from an offline kit and encrypted cloud archive. Clean-system recovery and comprehensive metadata comparison remain open. |
| 17 Mounts and resource limits | Linux FUSE mount, busy unmount and large imports are exercised. Editor save-pattern, full-disk, filesystem compatibility and resource profiling gates remain open. |
| 18 Production review | Independent cryptography and sync reviews and full release-gate reruns remain open. |

Keep independent copies of important files while these gates remain open.
