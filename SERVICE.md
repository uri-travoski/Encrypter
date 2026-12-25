# Durable recovery verification

The local policy model is test code. Deploying it as a service would reset throttles on restart and let multiple workers accept a code. The following requirements guide the durable backend.

1. Derive the vault scope from the selected vault's random public ID. Require trusted authentication from an unlocked vault for enrollment or replacement. Never let a recovery request register a seed.
2. Store an enrollment generation, exact recovery ID protected at rest, secret reference, highest consumed counter, failed count and cooldown deadline. Keep the seed under separate protected storage. Use server time only.
3. Apply source throttling before expensive work. Within a transaction, lock the vault enrollment, check cooldown, ID, code and counter. Use the same public failure response for every rejection. Never record the code, raw ID, seed or QR payload in logs. Persist failure counters before returning.
4. On success atomically advance the counter and create a unique pending recovery bound to generation, challenge and device session. Commit before replying. A timed code alone cannot authorize a second release on retry. A pending recovery grants no access to the vault.
5. Invalidate pending requests on cancellation, enrollment change or expiration. Recovery release belongs to step 10. If the database, secret store or trusted clock fails, issue no approval. After restoring a stale database, suspend recovery until counters and revocations can be reconciled against a trusted checkpoint.

## Acceptance tests

- Send 32 concurrent requests with the same valid code through two workers. Observe exactly one pending request and one committed counter advance.
- Force a crash before commit, after commit and before response. Restart and verify no duplicate approvals, including after a client timeout.
- Verify a cooldown survives restart and remains scoped to the correct vault. Exercise clock rollback and the exact cooldown boundary.
- Race enrollment replacement against approval. Verify the old generation can never be redeemed.
- Simulate unavailable storage and an older database backup. Verify the service fails closed without preventing ordinary offline vault access.

## Implemented local boundary

The service feature includes a SQLite backend with immediate transactions. A trusted host must supply enrollment authorization, immutable credential lookup, source identity, device sessions, fresh challenges, time and an independent durable checkpoint. Tests use synthetic dependencies. A random checkpoint detects a stale whole-database restore under these assumptions. It does not authenticate individual rows against malicious server edits. The service advances the external checkpoint before committing locally. A crash in this interval suspends the entire deployment until operator reconciliation. Keep the service database off cloud sync folders.

A source has five attempts over 300 seconds. Five failures against a vault cause a 300-second cooldown across sources. A pending request expires after 300 seconds. Concurrent retries can trigger the cooldown. A successful request never releases a key. No production server, external secret store, identity service or network endpoint is included.
