# A post-quantum encrypted folder vault

**Product and engineering plan · Draft for review**

Build a single-user vault that works offline, encrypts locally, and can replicate independently to Google Drive and OneDrive. A user can browse an entire tree while keeping only selected folders downloaded. Start with an in-app file browser on all platforms. Add desktop mounts after crash recovery and concurrent writes pass testing.

## 1. What users can rely on

- A successful local save means the encrypted data and the record needed to reopen it are durable locally. Show a separate confirmation for each verified cloud copy. A device lost before upload can take pending changes with it.
- A damaged data object affects only the file revision that owns it. Users can open healthy files, identify the affected revision, and restore from another copy. Never silently return zeros, an empty folder, or an older revision as current.
- One lost key header or index must be recoverable. Keep independent redundant key records, a recovery kit, and a rebuildable index. Loss of all usable keys or every copy of a revision is irreversible.
- Protect against cloud inspection, modification and accidental damage. An unlocked compromised device, a malicious authorized client, or an editor that saves plaintext elsewhere can expose data. A provider can deny access. A fresh device cannot prove it has the latest history without a trusted external checkpoint.

## 2. Everyday workflow

1. Create a vault, choose providers and a strong passphrase, save a recovery kit outside both accounts, and test recovery. Offer managed recovery by ID and authenticator code separately. Show which copies are protected.
2. Import by copying. Detect source changes during reads and retry unstable files. Verify the encrypted copy by reading it back. Keep originals until the user separately chooses deletion. Warn that previously synced plaintext may remain in provider history.
3. Browse decrypted names after unlock. Choose online-only, keep offline, or download now per folder. Apply pinning to new descendants. Unpinning evicts only verified, recoverable cache entries. Never evict pending edits or the last known good copy. Report insufficient space before pinning.
4. Open and edit on demand. Stream verified ranges. Stage writes in encrypted local storage. Save a new immutable revision on flush or close with durable journaling. Treat editor temporary-file replacement as a save where possible. Preserve interrupted drafts. Lock blocks new reads, handles open writers safely, and reports outstanding plaintext exports.
5. Export to a user-selected location outside cloud sync roots. Check available space, verify all data, then publish the completed file. Prompt on collisions. Report partial folder exports per file. Explain that external apps may retain copies, thumbnails and recent-file history.
6. Show local, uploading, pending verification, verified, offline, conflict and repair states per provider. Include pending bytes and last successful restore test. A green overall status requires every configured replica to be current and verified.

## 3. Cryptography and storage format

Use a reviewed cryptographic library and a versioned format. Commission independent review before trusting valuable files to it.

- Generate a random 256-bit vault secret locally. Derive independent wrapping and authentication keys with domain-separated HKDF-SHA-384. Derive a password wrapping key with Argon2id and a unique random salt. Start testing at the [RFC 9106](https://www.rfc-editor.org/rfc/rfc9106.html) second profile of 64 MiB, three passes and four lanes. Measure on the slowest phone, store parameters, bound untrusted inputs and never downgrade silently. Offline password guessing remains possible.
- Use [AES-256-GCM](https://csrc.nist.gov/pubs/sp/800/38/d/final) with full authentication tags and strict nonce uniqueness. Use a fresh random key per new file revision, distinct keys for metadata, and unique chunk counters within each revision. Never re-encrypt changed bytes under a reused key and counter. Retries resend sealed bytes. Use a reviewed key-wrapping construction for secret records.
- Bind vault ID, object type, format version, revision, file ID and chunk position to authentication. Authenticate total length, count, ordering and encrypted object digests in the revision record. Reject truncation, swaps, extra data and unknown mandatory versions. Keep sensitive fields inside ciphertext. Authenticate before releasing each chunk.
- Use symmetric encryption for storage. For public-key device enrollment or recovery transport, use a reviewed authenticated protocol incorporating [ML-KEM-768](https://csrc.nist.gov/pubs/fips/203/final) with verified endpoint identities. ML-KEM establishes a secret and needs separate authentication. Start with manual offline enrollment if the protocol is unavailable. Document remaining dependencies on provider login, TLS and recovery services. Avoid claiming end-to-end post-quantum protection until all paths are assessed against [NIST guidance](https://csrc.nist.gov/projects/post-quantum-cryptography/faqs).

### Damage containment

Use opaque random remote object names in a flat or randomly sharded layout. Store one independently readable encrypted record per item revision. Include stable item ID, parent ID, original name, timestamps, supported attributes, predecessor IDs, wrapped content key and content references. A rename or move creates a metadata revision and reuses the same item's content. Never deduplicate across files. Use independently authenticated chunks starting at 4 MiB, packed into larger immutable objects belonging to one file to limit API requests. Benchmark full rewrites of large files before adding changed-block reuse.

Keep duplicate independent copies of critical metadata and key envelopes under separate object IDs. Make directory listings derivable from child records. Losing a parent record must still allow discovery of children by scanning all objects. Present orphaned items under Recovered with their known names. Directory renames need no descendant rewrite. Rebuild the encrypted local database from remote records and local pending objects. Never rely on a single catalog, log, or database for access. Keep multiple generations of authenticated checkpoints for faster starts.

The provider sees ciphertext sizes, object counts, cloud timestamps, account and traffic patterns. Pad small records and optionally file tails to buckets. Explain the storage cost. Encrypt embedded metadata with content. Keep plaintext names out of logs, search indexes and notifications. Store provider tokens separately in platform credential storage.

## 4. Recovery and key changes

| Mode | How it works | Trust and failure |
|---|---|---|
| Offline kit | A printable random 256-bit recovery secret and independent wrapped vault secret, vault ID and format information. Verify by reopening a sample before setup finishes. | Keep offline and separate from cloud storage. The kit grants vault access to its holder. |
| Recovery ID plus authenticator | Choose any text containing a literal @ character. Pair a [TOTP](https://www.rfc-editor.org/rfc/rfc6238.html) authenticator with a trusted recovery service. | This design trusts a service with key recovery. The ID identifies the enrollment. Only the authenticator proves possession. Service outage blocks this route. |

### Managed recovery, step by step

1. From an unlocked vault, choose any ID containing @, including @ alone, a@b, or more than one @. Preserve exact case, spaces and Unicode. Show a confirmation preview with whitespace visible. Never validate a domain, contact a mailbox, or send a message. Scope IDs to a random vault ID from the selected vault so unrelated users can choose the same string.
2. Pair an authenticator using a unique random seed and a QR code with an opaque account label. Confirm a fresh six-digit code before enabling recovery. Treat the seed and QR as secrets. Keep the TOTP verifier separate from the hardware-protected recovery key service. Register a separately wrapped recovery copy of the vault key.
3. On a replacement device, open the encrypted vault using existing storage access. Select Forgot password, enter the exact recovery ID and the current code. Cloud login is a separate prerequisite for fetching a cloud-only vault. A recovery ID cannot restore provider access.
4. Verify on the service with server time, a 30-second period and at most one adjacent period each way. Enforce durable throttling per vault and source before verification. Return uniform failures. Atomically consume successful time steps across all replicas, including enrollment. Never derive a vault key from these inputs. Keep verifier secrets out of synced vaults.
5. Notify enrolled devices in-app and allow cancellation during a recovery delay. Bind a short-lived, single-use release to the requesting device session. Require a fresh code if the approval expires. Restore locally and verify the vault before changing the password. Protect changes to enrollment with an existing trusted credential.
6. If the authenticator is lost or the service unavailable, use the offline kit or an already unlocked trusted device. No support override. A public ID plus a standard TOTP code gives one authentication factor under [NIST guidance](https://pages.nist.gov/800-63-4/sp800-63b.html). Offer an additional device approval or recovery secret for users who require two independent factors.

After recovery, set a new password locally and replicate new versioned envelopes. Handle competing password changes as conflicts. Changing a password rewraps the secret. Old headers and passwords can still unlock historical copies. On suspected compromise, revoke sessions, create a new vault secret, re-encrypt into a new vault, verify every replica, and retire old access. Previously copied plaintext or ciphertext cannot be recalled.

## 5. Sync protocol

Use direct provider APIs with one app-managed encrypted root per provider. Keep the working cache outside desktop sync folders. Avoid having a second sync engine edit the same root. Link a second provider only after verifying the vault identity. Support one provider alone or both as peers. Never merge unrelated roots automatically.

1. Persist sealed objects and a local operation ID before acknowledging a save. Use crash-safe filesystem flushes and a transactional journal. Keep enough information on disk to reconstruct pending work if the database fails.
2. Upload immutable content first. Verify remote bytes against the authenticated digest using readback by default. Upload the encrypted revision record last, followed by its redundant copy. Verify both. Distinguish provider acceptance from verification. Budget for readback bandwidth.
3. On download, authenticate records, check dependencies and verify bytes before presenting a revision as available. If metadata arrives first, show pending and retain the previous verified version. Never assume cloud listing order or cross-provider atomicity.
4. Track provider-specific object IDs, change cursors, verified revisions and retry queues. Persist progress before advancing cursors. Replay safely after crashes. Use resumable uploads, bounded concurrency, exponential backoff with jitter and provider retry hints. After an ambiguous response, reconcile by object identity and digest before retrying.
5. Use [Google Drive changes](https://developers.google.com/workspace/drive/api/guides/manage-changes) with a start token captured before initial enumeration and [resumable uploads](https://developers.google.com/workspace/drive/api/guides/manage-uploads). Use pre-generated IDs where supported. Drive names can repeat. Use [Microsoft Graph delta](https://learn.microsoft.com/en-us/graph/api/driveitem-delta) and [upload sessions](https://learn.microsoft.com/en-us/graph/api/driveitem-createuploadsession) with collision failure. Follow all pages. On expired cursors or HTTP 410, rescan and reconcile without inferring deletions.
6. Compare authenticated predecessor histories by item ID. Preserve concurrent heads. Create a resolving revision referencing all competing heads after user selection. Never settle conflicts by wall-clock time. Replicate verified missing objects between providers without generating new revisions. Periodically audit both replicas independently.

### Failure handling

| Event | Required outcome |
|---|---|
| Two offline edits, same name created twice, or divergent moves | Keep both versions or locations visible. Offer compare, rename, restore and keep both. Detect folder cycles before applying moves. |
| Delete versus edit, or new child under deleted folder | Preserve the edit or child in Recovered and show the deletion conflict. A folder delete covers only known descendants. |
| App deletion | Write authenticated deletion records and offer undo. Preview bulk changes. Keep history for at least 90 days by default. Disable automatic permanent cleanup in v1. |
| Old device returns | Reconcile history before publishing. Keep deletion records until every active device acknowledges them. Require a fresh scan after retirement, preserving unsent drafts. |
| Provider deletion, shared access revoked, empty listing or wrong account | Pause destructive actions. Check account and vault IDs. Treat missing objects as unavailable. Never translate cloud disappearance into app deletion. |
| Quota full, token expired, throttling, Wi-Fi loss or Android task killed | Keep pending changes locally, resume safely and show the affected provider. Other replicas continue. Stop accepting writes before local disk exhaustion. |
| Corrupt or missing chunk, bad key envelope or damaged index | Quarantine the bad copy. Fetch a matching verified replica or backup. Rebuild indexes. Repair to a fresh object and retain evidence. If recovery fails, identify affected items. |
| Mass changes, ransomware or rollback | Freeze propagation of suspicious batches and all cleanup. Compare trusted checkpoints. Offer a read-only preview and restore into a separate location. |
| Unicode, case collisions, Windows reserved names or long paths | Preserve original encrypted names. Use reversible local aliases and explicit export collision handling. Never overwrite silently. |
| Symlinks, hard links, special files, ACLs and alternate streams | Initially support regular files and directories. Detect unsupported semantics and report before import. Never follow links outside the selected root. Reject traversal on restore. |
| Interrupted folder operation or format upgrade | Journal per-item progress and show partial completion. Resume or reverse with new revisions. Migrate by verified copy with old format retained. Older clients open read-only or refuse safely. |

## 6. Lightweight platform design

Share a Rust library for cryptography, storage, reconciliation, and recovery. Use thin native interfaces, bounded streaming buffers, lazy tree loading, incremental indexing and a configurable encrypted cache. Benchmark two concurrent transfers initially. Target under 100 MiB idle desktop memory and measure peak unlock memory separately. Track battery, API calls, bandwidth and time to list 100,000 entries. Avoid permanent polling.

| Platform | x86-64 and ARM64 delivery |
|---|---|
| Linux | Native builds and optional FUSE mount. In-app browser works without mount privileges. |
| Windows | Native builds. Validate signed mount driver availability separately on both architectures. Ship browser access independently. |
| Android | Kotlin shell with Rust via JNI for [both ABIs](https://developer.android.com/ndk/guides/abis). Expose unlocked items via [Storage Access Framework](https://developer.android.com/guide/topics/providers/document-provider). Use scheduled background work and visible user-initiated transfers. Show pending status when the OS defers sync. |

ARM means 64-bit here. Evaluate 32-bit ARM separately. Test mounts with random writes, memory mapping, office save patterns, locks, open deletes and forced unmounts. Exclude live databases and VM disks from concurrent multi-device use. Provide one-writer guidance for applications that need distributed locking.

## 7. Backup, verification and delivery

Keep a separate versioned encrypted backup offline or under independent immutable retention. Two writable clouds can replicate the same mistake. Include key records, metadata, history and data. Keep recovery secrets separately. Run scheduled integrity scans and practice restoring to a clean device with only backup and recovery kit. Report the last verified backup date and any missing revisions.

1. **Local prototype.** Freeze threat model and format test vectors. Build import, browse, export, kit recovery and index rebuild. Test identical vaults across all six platform and architecture combinations.
2. **Single-provider beta.** Implement Drive, offline pinning, conflict handling and non-destructive recovery. Add OneDrive against the same test suite. Test real provider accounts and simulated failures.
3. **Dual-provider beta.** Exercise asymmetric outages, stale devices, duplicate events, interrupted repairs, mass deletions and recovery from either provider alone. Add managed recovery after a separate security review.
4. **Release gates.** Fuzz untrusted records, inject crashes at each persistence boundary, flip bits and remove every object class in turn. Randomize multi-device operation and delivery order. Require byte-identical restores, no silent overwrites, no disappearance of acknowledged local edits after simulated crashes on intact storage, and continued access to unrelated files. Verify lost-phone and service-outage recovery. Complete independent cryptography and sync audits before production.
5. **Desktop mounts and optimization.** Release only after filesystem compatibility tests. Measure storage amplification before introducing cleanup. Permanent pruning needs a verified backup, explicit user approval, a reachability scan across all retained revisions, and protection for offline devices.

## 8. Sequential implementation queue

Use one implementation agent at a time. For each row, read the prior tests, implement the smallest working change, add failure cases, run the full relevant suite and record evidence. Review the diff before moving on. If a gate fails, fix that step before starting the next one. Use synthetic data until the security and restore gates pass.

| Step | Deliverable | Evidence required to advance |
|---|---|---|
| 01 | Recovery ID parser | Round-trip arbitrary UTF-8 containing @, reject missing @, redact diagnostics. |
| 02 | Service-side TOTP matching | Check standard test vectors, malformed input, skew boundaries and expiry. |
| 03 | Recovery policy model | Simulate enrollment, exact ID matching, replay rejection, rate limiting and cross-vault isolation in memory. No actual key release. |
| 04 | Durable verification service | Transactionally persist attempts and consumed steps. Race two workers, restart after a crash, verify only one successful redemption, and fail closed on storage outage. |
| 05 | Authenticator enrollment | Pair with a real authenticator on a test device. Confirm a fresh code. Exercise rotation, cancellation and loss of phone. |
| 06 | Vault format specification | Document algorithms, key hierarchy, nonce rules, versioning, limits and test vectors. Review design before using real secrets. |
| 07 | Local vault keys and offline kit | Reopen a synthetic vault with password and kit independently. Recover after damaging each redundant header in turn. |
| 08 | Encrypted file and metadata storage | Round-trip a folder tree. Corrupt each record class separately. Verify unrelated data and names remain available. |
| 09 | Durable saves and local browser | Interrupt every write phase, rebuild the catalog and recover drafts. Verify no plaintext in application-managed caches. |
| 10 | Managed key recovery | Integrate reviewed key escrow and authenticated device-bound release. Confirm a fresh device restores with ID and code, and revoked enrollments fail. |
| 11 | Offline change history | Simulate two-device conflicts and deletions in every order. Prove no silent overwrite in the test suite. |
| 12 | Google Drive | Use a disposable account to test interrupted uploads, duplicate events, quota exhaustion and full recovery. |
| 13 | OneDrive | Repeat the same suite including invalidated delta tokens and expired sessions. |
| 14 | Dual-cloud reconciliation | Disconnect either provider and restore from the other. Inject missing objects, stale histories and bulk deletions. |
| 15 | Platform clients | Test browser, selective sync, lock, export and background tasks on Linux, Windows and Android, each on x86-64 and ARM64. |
| 16 | Backup and repair | Restore to a clean system using only an offline backup and recovery kit. Compare every file and metadata field. |
| 17 | Mounts and resource limits | Test editor save patterns, disk-full conditions and forced unmount. Measure CPU, RAM, network and battery use. |
| 18 | Production review | Complete independent cryptography and sync reviews, fix findings, rerun all restore tests and document residual risks. |
