//! Local SQLite prototype for managed recovery verification and pending requests.

use crate::{totp_verification::verify_totp, RecoveryId};
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use std::{fmt, path::Path, time::Duration};
use zeroize::Zeroizing;

pub type VaultId = [u8; 32];
pub type SourceId = [u8; 32];
pub type SessionId = [u8; 32];
pub type ChallengeId = [u8; 32];
pub type Checkpoint = [u8; 32];

const INITIAL_CHECKPOINT: Checkpoint = [0; 32];
const THROTTLE_LIMIT: i64 = 5;
const COOLDOWN_SECONDS: i64 = 300;
const PENDING_LIFETIME_SECONDS: i64 = 300;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Rejected;

impl fmt::Display for Rejected {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("recovery request rejected")
    }
}

impl std::error::Error for Rejected {}

impl From<rusqlite::Error> for Rejected {
    fn from(_: rusqlite::Error) -> Self {
        Self
    }
}

impl From<std::num::TryFromIntError> for Rejected {
    fn from(_: std::num::TryFromIntError) -> Self {
        Self
    }
}

pub struct EnrollmentSecrets {
    pub id: RecoveryId,
    pub seed: Zeroizing<Vec<u8>>,
}

/// Dependencies supplied by the service operator. Bind each instance to a single
/// database deployment. Separate trusted storage must durably retain its
/// checkpoint across database restores. Callbacks must not reenter this store.
pub trait TrustedServices {
    fn now(&self) -> Result<u64, Rejected>;

    /// A unique, immutable credential record prepared by the trusted enrollment
    /// flow for this vault and generation. Replacement uses a fresh random seed.
    fn lookup(&self, vault: VaultId, generation: u64) -> Result<EnrollmentSecrets, Rejected>;

    /// Verify an existing trusted credential specific to this vault and generation.
    fn authorize_enrollment(
        &self,
        vault: VaultId,
        generation: u64,
        credential: &[u8],
    ) -> Result<(), Rejected>;

    /// Durably stage an immutable enrollment so that lookup can resolve it.
    /// An identical retry must be idempotent. Never overwrite another pairing
    /// at this vault and generation. A failed SQLite install can leave a staged
    /// enrollment for reconciliation.
    fn stage_enrollment(
        &self,
        _vault: VaultId,
        _generation: u64,
        _id: &RecoveryId,
        _seed: &[u8],
    ) -> Result<(), Rejected> {
        Err(Rejected)
    }

    /// All zeroes identify a deployment that has never been initialized.
    fn checkpoint(&self) -> Result<Checkpoint, Rejected>;

    /// Atomically compare and durably replace the current checkpoint. A failure
    /// whose outcome is uncertain can require operator reconciliation.
    fn advance_checkpoint(&self, expected: Checkpoint, next: Checkpoint) -> Result<(), Rejected>;
}

pub struct RecoveryRequest<'a> {
    pub vault: VaultId,
    /// Opaque identifier derived from the source by the trusted service boundary.
    pub source: SourceId,
    /// Authenticated requesting device session.
    pub session: SessionId,
    /// Challenge assigned by the trusted service to this request.
    pub challenge: ChallengeId,
    pub id: &'a str,
    pub code: &'a str,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PendingRecovery {
    pub vault: VaultId,
    pub generation: u64,
    pub step: u64,
    pub session: SessionId,
    pub challenge: ChallengeId,
    pub expires_at: u64,
}

pub struct RecoveryStore<'a> {
    db: Connection,
    trusted: &'a dyn TrustedServices,
}

impl<'a> RecoveryStore<'a> {
    pub fn open(
        path: impl AsRef<Path>,
        trusted: &'a dyn TrustedServices,
    ) -> Result<Self, Rejected> {
        let mut db = Connection::open(path)?;
        db.busy_timeout(Duration::from_secs(5))?;
        db.pragma_update(None, "synchronous", "FULL")?;
        db.pragma_update(None, "foreign_keys", "ON")?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let version: i64 = tx.pragma_query_value(None, "user_version", |row| row.get(0))?;
        match version {
            0 => {
                if trusted.checkpoint()? != INITIAL_CHECKPOINT {
                    return Err(Rejected);
                }
                let now = service_time(trusted)?;
                tx.execute_batch(SCHEMA)?;
                tx.execute(
                    "INSERT INTO state VALUES (1, ?1, ?2)",
                    params![INITIAL_CHECKPOINT, now],
                )?;
                commit_checked(tx, trusted, INITIAL_CHECKPOINT, now)?;
            }
            1 => {
                checked_state(&tx, trusted)?;
                tx.commit()?;
            }
            _ => return Err(Rejected),
        }
        Ok(Self { db, trusted })
    }

    /// Install the next generation after proving enrollment authorization and
    /// consuming its confirmation step.
    pub fn install_enrollment(
        &mut self,
        vault: VaultId,
        generation: u64,
        credential: &[u8],
        code: &str,
    ) -> Result<(), Rejected> {
        self.install(vault, generation, credential, |trusted, now| {
            let secret = trusted.lookup(vault, generation)?;
            verify_step(&secret.seed, code, now)?.ok_or(Rejected)
        })
    }

    pub(crate) fn install_pairing(
        &mut self,
        vault: VaultId,
        generation: u64,
        credential: &[u8],
        code: &str,
        id: &RecoveryId,
        seed: &[u8],
    ) -> Result<(), Rejected> {
        self.install(vault, generation, credential, |trusted, now| {
            let step = verify_step(seed, code, now)?.ok_or(Rejected)?;
            trusted.stage_enrollment(vault, generation, id, seed)?;
            Ok(step)
        })
    }

    fn install(
        &mut self,
        vault: VaultId,
        generation: u64,
        credential: &[u8],
        confirmation: impl FnOnce(&dyn TrustedServices, i64) -> Result<i64, Rejected>,
    ) -> Result<(), Rejected> {
        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (checkpoint, now) = checked_state(&tx, self.trusted)?;
        let current: Option<i64> = tx
            .query_row(
                "SELECT generation FROM enrollment WHERE vault = ?1",
                [vault],
                |row| row.get(0),
            )
            .optional()?;
        let generation_sql = i64::try_from(generation)?;
        if current.unwrap_or(0).checked_add(1) != Some(generation_sql) {
            return Err(Rejected);
        }
        self.trusted
            .authorize_enrollment(vault, generation, credential)?;
        let step = confirmation(self.trusted, now)?;
        tx.execute("DELETE FROM pending WHERE vault = ?1", [vault])?;
        tx.execute(
            "INSERT INTO enrollment (vault, generation, last_step, failures, locked_until)
             VALUES (?1, ?2, ?3, 0, 0)
             ON CONFLICT(vault) DO UPDATE SET generation = excluded.generation,
                 last_step = excluded.last_step, failures = 0, locked_until = 0",
            params![vault, generation_sql, step],
        )?;
        commit_checked(tx, self.trusted, checkpoint, now)
    }

    /// Rate-limit the source before consulting the vault or secret lookup.
    /// Protect the step update and pending row with one write transaction.
    pub fn request(&mut self, request: RecoveryRequest<'_>) -> Result<PendingRecovery, Rejected> {
        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (checkpoint, now) = checked_state(&tx, self.trusted)?;
        let result = if admit_source(&tx, request.source, now)? {
            verify_request(&tx, self.trusted, request, now)?
        } else {
            None
        };
        commit_checked(tx, self.trusted, checkpoint, now)?;
        result.ok_or(Rejected)
    }

    /// Check that a pending record still exists and remains bound to its
    /// authenticated context. This is a point-in-time check for the service.
    pub fn pending(&mut self, pending: PendingRecovery) -> Result<(), Rejected> {
        self.check_pending(pending, false)
    }

    /// The caller must authorize cancellation before invoking this method.
    pub fn cancel(&mut self, pending: PendingRecovery) -> Result<(), Rejected> {
        self.check_pending(pending, true)
    }

    fn check_pending(&mut self, pending: PendingRecovery, cancel: bool) -> Result<(), Rejected> {
        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (checkpoint, now) = checked_state(&tx, self.trusted)?;
        let predicate = " WHERE vault = ?1 AND generation = ?2 AND step = ?3 AND session = ?4
                           AND challenge = ?5 AND expires_at = ?6 AND expires_at > ?7";
        let args = params![
            pending.vault,
            i64::try_from(pending.generation)?,
            i64::try_from(pending.step)?,
            pending.session,
            pending.challenge,
            i64::try_from(pending.expires_at)?,
            now
        ];
        let found = if cancel {
            tx.execute(&format!("DELETE FROM pending{predicate}"), args)? == 1
        } else {
            tx.query_row(
                &format!("SELECT EXISTS (SELECT 1 FROM pending{predicate})"),
                args,
                |row| row.get::<_, bool>(0),
            )?
        };
        commit_checked(tx, self.trusted, checkpoint, now)?;
        found.then_some(()).ok_or(Rejected)
    }
}

const SCHEMA: &str = "
    CREATE TABLE state (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        checkpoint BLOB NOT NULL CHECK (length(checkpoint) = 32),
        last_time INTEGER NOT NULL
    ) STRICT;
    CREATE TABLE enrollment (
        vault BLOB PRIMARY KEY NOT NULL,
        generation INTEGER NOT NULL,
        last_step INTEGER NOT NULL,
        failures INTEGER NOT NULL,
        locked_until INTEGER NOT NULL,
        UNIQUE (vault, generation)
    ) STRICT;
    CREATE TABLE source_throttle (
        source BLOB PRIMARY KEY NOT NULL,
        count INTEGER NOT NULL,
        deadline INTEGER NOT NULL
    ) STRICT;
    CREATE INDEX source_deadline ON source_throttle (deadline);
    CREATE TABLE pending (
        vault BLOB NOT NULL,
        generation INTEGER NOT NULL,
        step INTEGER NOT NULL,
        session BLOB NOT NULL,
        challenge BLOB NOT NULL,
        expires_at INTEGER NOT NULL,
        PRIMARY KEY (vault, generation, step),
        FOREIGN KEY (vault, generation) REFERENCES enrollment (vault, generation)
    ) STRICT;
    CREATE INDEX pending_expiry ON pending (expires_at);
    PRAGMA user_version = 1;
";

fn service_time(trusted: &dyn TrustedServices) -> Result<i64, Rejected> {
    let now = i64::try_from(trusted.now()?)?;
    now.checked_add(COOLDOWN_SECONDS).ok_or(Rejected)?;
    Ok(now)
}

fn checked_state(
    tx: &Transaction<'_>,
    trusted: &dyn TrustedServices,
) -> Result<(Checkpoint, i64), Rejected> {
    let (checkpoint, last_time): (Checkpoint, i64) = tx.query_row(
        "SELECT checkpoint, last_time FROM state WHERE singleton = 1",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    let now = service_time(trusted)?;
    if checkpoint == INITIAL_CHECKPOINT || trusted.checkpoint()? != checkpoint || now < last_time {
        return Err(Rejected);
    }
    Ok((checkpoint, now))
}

fn commit_checked(
    tx: Transaction<'_>,
    trusted: &dyn TrustedServices,
    checkpoint: Checkpoint,
    now: i64,
) -> Result<(), Rejected> {
    let mut next = [0; 32];
    getrandom::fill(&mut next).map_err(|_| Rejected)?;
    if next == INITIAL_CHECKPOINT || next == checkpoint {
        return Err(Rejected);
    }
    tx.execute(
        "UPDATE state SET checkpoint = ?1, last_time = ?2 WHERE singleton = 1",
        params![next, now],
    )?;
    tx.execute("DELETE FROM pending WHERE expires_at <= ?1", [now])?;
    // Advance while holding the database write lock. If this succeeds and
    // SQLite cannot commit, subsequent calls stop at the checkpoint mismatch.
    trusted.advance_checkpoint(checkpoint, next)?;
    tx.commit()?;
    Ok(())
}

fn admit_source(tx: &Transaction<'_>, source: SourceId, now: i64) -> Result<bool, Rejected> {
    tx.execute("DELETE FROM source_throttle WHERE deadline <= ?1", [now])?;
    let count: Option<i64> = tx
        .query_row(
            "SELECT count FROM source_throttle WHERE source = ?1",
            [source],
            |row| row.get(0),
        )
        .optional()?;
    if count.unwrap_or(0) >= THROTTLE_LIMIT {
        return Ok(false);
    }
    tx.execute(
        "INSERT INTO source_throttle VALUES (?1, 1, ?2)
         ON CONFLICT(source) DO UPDATE SET count = count + 1",
        params![source, now + COOLDOWN_SECONDS],
    )?;
    Ok(true)
}

fn verify_step(seed: &[u8], code: &str, now: i64) -> Result<Option<i64>, Rejected> {
    verify_totp(seed, code, u64::try_from(now)?)
        .map_err(|_| Rejected)?
        .map(i64::try_from)
        .transpose()
        .map_err(Rejected::from)
}

fn verify_request(
    tx: &Transaction<'_>,
    trusted: &dyn TrustedServices,
    request: RecoveryRequest<'_>,
    now: i64,
) -> Result<Option<PendingRecovery>, Rejected> {
    let Some((generation, last_step, failures, locked_until)) = tx
        .query_row(
            "SELECT generation, last_step, failures, locked_until FROM enrollment WHERE vault = ?1",
            [request.vault],
            |row| {
                Ok((
                    row.get::<_, i64>(0)?,
                    row.get::<_, i64>(1)?,
                    row.get::<_, i64>(2)?,
                    row.get::<_, i64>(3)?,
                ))
            },
        )
        .optional()?
    else {
        return Ok(None);
    };
    if now < locked_until {
        return Ok(None);
    }
    let generation_id = u64::try_from(generation)?;
    let Ok(secret) = trusted.lookup(request.vault, generation_id) else {
        return Ok(None);
    };
    let step = verify_step(&secret.seed, request.code, now).ok().flatten();
    let Some(step) = step.filter(|step| *step > last_step && request.id == secret.id.as_str())
    else {
        let (failures, locked_until) = if failures + 1 >= THROTTLE_LIMIT {
            (0, now + COOLDOWN_SECONDS)
        } else {
            (failures + 1, 0)
        };
        tx.execute(
            "UPDATE enrollment SET failures = ?1, locked_until = ?2 WHERE vault = ?3",
            params![failures, locked_until, request.vault],
        )?;
        return Ok(None);
    };
    let expires_at = now + PENDING_LIFETIME_SECONDS;
    tx.execute(
        "UPDATE enrollment SET last_step = ?1, failures = 0, locked_until = 0 WHERE vault = ?2",
        params![step, request.vault],
    )?;
    tx.execute(
        "INSERT INTO pending VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
        params![
            request.vault,
            generation,
            step,
            request.session,
            request.challenge,
            expires_at
        ],
    )?;
    Ok(Some(PendingRecovery {
        vault: request.vault,
        generation: generation_id,
        step: u64::try_from(step)?,
        session: request.session,
        challenge: request.challenge,
        expires_at: u64::try_from(expires_at)?,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::enrollment::Pairing;
    use std::{
        cell::{Cell, RefCell},
        collections::HashMap,
    };
    use totp_rs::{Algorithm, Builder};

    const ID: &str = "private@synthetic.example";
    const SEED: &[u8] = b"unique synthetic checkpoint test secret";
    const VAULT: VaultId = [1; 32];

    #[derive(Clone, Copy)]
    enum CheckpointMode {
        Healthy,
        FailBeforeWrite,
        FailAfterWrite,
    }

    type Staged = HashMap<(VaultId, u64), EnrollmentSecrets>;

    struct Services {
        checkpoint: Cell<Checkpoint>,
        mode: Cell<CheckpointMode>,
        now: Cell<u64>,
        lookups: Cell<usize>,
        staged: RefCell<Staged>,
    }

    impl Services {
        fn new() -> Self {
            Self {
                checkpoint: Cell::new(INITIAL_CHECKPOINT),
                mode: Cell::new(CheckpointMode::Healthy),
                now: Cell::new(300),
                lookups: Cell::new(0),
                staged: RefCell::default(),
            }
        }
    }

    impl TrustedServices for Services {
        fn now(&self) -> Result<u64, Rejected> {
            Ok(self.now.get())
        }

        fn lookup(&self, vault: VaultId, generation: u64) -> Result<EnrollmentSecrets, Rejected> {
            self.lookups.set(self.lookups.get() + 1);
            if let Some(staged) = self.staged.borrow().get(&(vault, generation)) {
                return Ok(EnrollmentSecrets {
                    id: staged.id.clone(),
                    seed: staged.seed.clone(),
                });
            }
            Ok(EnrollmentSecrets {
                id: RecoveryId::new(ID).unwrap(),
                seed: Zeroizing::new(SEED.to_vec()),
            })
        }

        fn authorize_enrollment(
            &self,
            _: VaultId,
            _: u64,
            credential: &[u8],
        ) -> Result<(), Rejected> {
            (credential == b"trusted").then_some(()).ok_or(Rejected)
        }

        fn stage_enrollment(
            &self,
            vault: VaultId,
            generation: u64,
            id: &RecoveryId,
            seed: &[u8],
        ) -> Result<(), Rejected> {
            use std::collections::hash_map::Entry;
            match self.staged.borrow_mut().entry((vault, generation)) {
                Entry::Occupied(existing) => {
                    let existing = existing.get();
                    (existing.id == *id && &existing.seed[..] == seed)
                        .then_some(())
                        .ok_or(Rejected)
                }
                Entry::Vacant(entry) => {
                    entry.insert(EnrollmentSecrets {
                        id: id.clone(),
                        seed: Zeroizing::new(seed.to_vec()),
                    });
                    Ok(())
                }
            }
        }

        fn checkpoint(&self) -> Result<Checkpoint, Rejected> {
            Ok(self.checkpoint.get())
        }

        fn advance_checkpoint(
            &self,
            expected: Checkpoint,
            next: Checkpoint,
        ) -> Result<(), Rejected> {
            if expected != self.checkpoint.get()
                || matches!(self.mode.get(), CheckpointMode::FailBeforeWrite)
            {
                return Err(Rejected);
            }
            self.checkpoint.set(next);
            if matches!(self.mode.get(), CheckpointMode::FailAfterWrite) {
                return Err(Rejected);
            }
            Ok(())
        }
    }

    fn code(now: u64) -> String {
        code_for_seed(SEED, now)
    }

    fn code_for_seed(seed: &[u8], now: u64) -> String {
        Builder::new()
            .with_algorithm(Algorithm::SHA1)
            .with_digits(6)
            .with_step_duration(30)
            .with_secret(seed.to_vec())
            .build()
            .unwrap()
            .generate(now)
            .to_string()
    }

    fn request(code: &str) -> RecoveryRequest<'_> {
        RecoveryRequest {
            vault: VAULT,
            source: [2; 32],
            session: [3; 32],
            challenge: [4; 32],
            id: ID,
            code,
        }
    }

    #[test]
    fn counts_sources_before_looking_up_secrets_and_keeps_secrets_out_of_sqlite() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("recovery.db");
        let services = Services::new();
        let mut store = RecoveryStore::open(&path, &services).unwrap();
        assert_eq!(
            store.install_enrollment(VAULT, 1, b"invalid", &code(300)),
            Err(Rejected)
        );
        assert_eq!(services.lookups.get(), 0);
        store
            .install_enrollment(VAULT, 1, b"trusted", &code(300))
            .unwrap();
        for _ in 0..THROTTLE_LIMIT {
            let mut unknown = request("123456");
            unknown.vault = [99; 32];
            assert_eq!(store.request(unknown), Err(Rejected));
        }
        drop(store);

        services.now.set(330);
        let mut store = RecoveryStore::open(&path, &services).unwrap();
        assert_eq!(store.request(request(&code(330))), Err(Rejected));
        assert_eq!(services.lookups.get(), 1);
        services.now.set(600);
        assert!(store.request(request(&code(600))).is_ok());
        drop(store);
        let bytes = std::fs::read(path).unwrap();
        for private in [ID.as_bytes(), SEED] {
            assert!(!bytes.windows(private.len()).any(|part| part == private));
        }
    }

    #[test]
    fn checkpoint_failure_rolls_back_counter_and_pending_row() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("recovery.db");
        let services = Services::new();
        let mut store = RecoveryStore::open(&path, &services).unwrap();
        store
            .install_enrollment(VAULT, 1, b"trusted", &code(300))
            .unwrap();
        services.now.set(330);
        services.mode.set(CheckpointMode::FailBeforeWrite);
        assert_eq!(store.request(request(&code(330))), Err(Rejected));
        services.mode.set(CheckpointMode::Healthy);
        let pending = store.request(request(&code(330))).unwrap();
        assert_eq!(pending.step, 11);
        assert_eq!(store.request(request(&code(330))), Err(Rejected));

        let different_session = PendingRecovery {
            session: [99; 32],
            ..pending
        };
        assert_eq!(store.pending(different_session), Err(Rejected));
        assert_eq!(store.cancel(different_session), Err(Rejected));
        assert!(store.pending(pending).is_ok());
        assert!(store.cancel(pending).is_ok());
        assert_eq!(store.pending(pending), Err(Rejected));
    }

    #[test]
    fn ambiguous_checkpoint_write_fails_closed_after_restart() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("recovery.db");
        let services = Services::new();
        let mut store = RecoveryStore::open(&path, &services).unwrap();
        store
            .install_enrollment(VAULT, 1, b"trusted", &code(300))
            .unwrap();
        services.now.set(330);
        services.mode.set(CheckpointMode::FailAfterWrite);
        assert_eq!(store.request(request(&code(330))), Err(Rejected));
        drop(store);

        services.mode.set(CheckpointMode::Healthy);
        assert!(matches!(
            RecoveryStore::open(path, &services),
            Err(Rejected)
        ));
    }
    fn pairing_seed(pairing: &Pairing) -> Zeroizing<Vec<u8>> {
        let uri = pairing.otpauth_uri().unwrap();
        let label = uri
            .split('/')
            .next_back()
            .unwrap()
            .split('?')
            .next()
            .unwrap();
        assert_eq!(label.len(), "Vault:".len() + 16);
        assert!(label.starts_with("Vault:"));
        assert!(!uri.contains(ID));
        assert!(uri.ends_with("&issuer=Vault&algorithm=SHA1&digits=6&period=30"));
        let secret = uri
            .split_once("?secret=")
            .unwrap()
            .1
            .split('&')
            .next()
            .unwrap();
        Zeroizing::new(
            base32::decode(base32::Alphabet::Rfc4648 { padding: false }, secret).unwrap(),
        )
    }

    #[test]
    fn pairing_cancellation_and_rotation_use_a_fresh_seed_and_consume_confirmation() {
        let directory = tempfile::tempdir().unwrap();
        let services = Services::new();
        let mut store =
            RecoveryStore::open(directory.path().join("recovery.db"), &services).unwrap();
        let private_id = RecoveryId::new(ID).unwrap();

        let cancelled = Pairing::new(VAULT, 1, private_id.clone()).unwrap();
        let abandoned_seed = pairing_seed(&cancelled);
        cancelled.cancel();
        assert!(services.staged.borrow().is_empty());

        let mut first = Pairing::new(VAULT, 1, private_id.clone()).unwrap();
        let initial = pairing_seed(&first);
        assert_eq!(initial.len(), 20);
        assert_ne!(&*initial, &*abandoned_seed);
        let svg = first.qr_svg().unwrap();
        assert!(svg.starts_with("<svg "));
        assert!(svg.ends_with("/></svg>"));
        assert!(svg.contains("M4 4h1v1h-1z"));
        assert_eq!(
            first.confirm(&mut store, b"trusted", "wrong"),
            Err(Rejected)
        );
        assert!(services.staged.borrow().is_empty());
        let confirmation = code_for_seed(&initial, 300);
        assert_eq!(
            first.confirm(&mut store, b"invalid", &confirmation),
            Err(Rejected)
        );
        assert!(services.staged.borrow().is_empty());
        first
            .confirm(&mut store, b"trusted", &confirmation)
            .unwrap();
        assert!(matches!(first.otpauth_uri(), Err(Rejected)));
        assert_eq!(store.request(request(&confirmation)), Err(Rejected));

        services.now.set(330);
        let old = store
            .request(request(&code_for_seed(&initial, 330)))
            .unwrap();
        let mut replacement = Pairing::new(VAULT, 2, private_id).unwrap();
        let next = pairing_seed(&replacement);
        assert_ne!(&*initial, &*next);
        let confirmation = code_for_seed(&next, 330);
        replacement
            .confirm(&mut store, b"trusted", &confirmation)
            .unwrap();
        assert_eq!(store.pending(old), Err(Rejected));
        assert_eq!(store.request(request(&confirmation)), Err(Rejected));

        services.now.set(360);
        assert_eq!(
            store
                .request(request(&code_for_seed(&next, 360)))
                .unwrap()
                .generation,
            2
        );
    }
}
