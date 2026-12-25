#![cfg(feature = "service")]
use recovery_id::{durable::*, RecoveryId};
use std::path::Path;
use std::sync::{
    atomic::{AtomicU64, Ordering::SeqCst},
    Barrier, Mutex,
};
use zeroize::Zeroizing;
const V: VaultId = [1; 32];
const ID: &str = " user@@🦋 ";
const SEED: &[u8] = b"12345678901234567890";
#[derive(Default)]
struct Trust {
    time: AtomicU64,
    point: Mutex<Checkpoint>,
    crash: Option<(std::path::PathBuf, String)>,
}
impl TrustedServices for Trust {
    fn now(&self) -> Result<u64, Rejected> {
        Ok(self.time.load(SeqCst))
    }
    fn authorize_enrollment(&self, _: VaultId, _: u64, credential: &[u8]) -> Result<(), Rejected> {
        if credential == b"device" {
            Ok(())
        } else {
            Err(Rejected)
        }
    }
    fn lookup(&self, _: VaultId, _: u64) -> Result<EnrollmentSecrets, Rejected> {
        Ok(EnrollmentSecrets {
            id: RecoveryId::new(ID).unwrap(),
            seed: Zeroizing::new(SEED.to_vec()),
        })
    }
    fn checkpoint(&self) -> Result<Checkpoint, Rejected> {
        Ok(*self.point.lock().unwrap())
    }
    fn advance_checkpoint(&self, expected: Checkpoint, next: Checkpoint) -> Result<(), Rejected> {
        let mut p = self.point.lock().unwrap();
        if *p != expected {
            return Err(Rejected);
        }
        if let Some((file, stage)) = &self.crash {
            if stage == "before" {
                std::process::exit(42);
            }
            std::fs::write(file, next).unwrap();
            if stage == "between" {
                std::process::exit(42);
            }
        }
        *p = next;
        Ok(())
    }
}
// Fixed independently computed HMAC-SHA1 fixtures for the RFC seed.
fn setup(path: &Path, t: &Trust) {
    t.time.store(300, SeqCst);
    let mut store = RecoveryStore::open(path, t).unwrap();
    assert!(store.install_enrollment(V, 1, b"fake", "403154").is_err());
    store.install_enrollment(V, 1, b"device", "403154").unwrap();
    t.time.store(330, SeqCst);
}
fn req(n: u8, code: &str) -> RecoveryRequest<'_> {
    RecoveryRequest {
        vault: V,
        source: [n; 32],
        session: [n; 32],
        challenge: [n; 32],
        id: ID,
        code,
    }
}
#[test]
fn race_then_restart() {
    let d = tempfile::tempdir().unwrap();
    let path = d.path().join("state");
    let t = Trust::default();
    setup(&path, &t);
    let barrier = Barrier::new(32);
    let winners = std::thread::scope(|s| {
        let handles: Vec<_> = (1..=32)
            .map(|n| {
                let (path, t, b) = (&path, &t, &barrier);
                s.spawn(move || {
                    b.wait();
                    RecoveryStore::open(path, t)
                        .and_then(|mut st| st.request(req(n, "481090")))
                        .is_ok()
                })
            })
            .collect();
        handles
            .into_iter()
            .map(|h| usize::from(h.join().unwrap()))
            .sum::<usize>()
    });
    assert_eq!(winners, 1);
    let mut st = RecoveryStore::open(&path, &t).unwrap();
    assert!(st.request(req(40, "481090")).is_err());
    t.time.store(360, SeqCst);
    assert!(st.request(req(41, "868912")).is_err()); // losing attempts triggered cooldown
    t.time.store(630, SeqCst);
    let pending = st.request(req(42, "191635")).unwrap();
    st.pending(pending).unwrap();
    st.cancel(pending).unwrap();
    assert!(st.pending(pending).is_err());
    drop(st);
    for file in std::fs::read_dir(d.path()).unwrap() {
        let bytes = std::fs::read(file.unwrap().path()).unwrap();
        for secret in [ID.as_bytes(), SEED, b"481090"] {
            assert!(!bytes.windows(secret.len()).any(|w| w == secret));
        }
    }
}
#[test]
fn rollback_and_unavailable_storage() {
    let d = tempfile::tempdir().unwrap();
    let path = d.path().join("state");
    let t = Trust::default();
    setup(&path, &t);
    let old = d.path().join("old");
    std::fs::copy(&path, &old).unwrap();
    let mut st = RecoveryStore::open(&path, &t).unwrap();
    st.request(req(1, "481090")).unwrap();
    drop(st);
    assert!(RecoveryStore::open(&old, &t)
        .and_then(|mut s| s.request(req(2, "481090")))
        .is_err());
    assert!(RecoveryStore::open(d.path(), &t).is_err());
}
#[test]
fn persist_throttle_after_reopen() {
    let d = tempfile::tempdir().unwrap();
    let path = d.path().join("state");
    let t = Trust::default();
    setup(&path, &t);
    for n in 1..=5 {
        let mut s = RecoveryStore::open(&path, &t).unwrap();
        let mut r = req(n, "481090");
        r.id = ID.trim();
        assert!(s.request(r).is_err());
    }
    let mut s = RecoveryStore::open(&path, &t).unwrap();
    t.time.store(629, SeqCst);
    assert!(s.request(req(9, "191635")).is_err());
    t.time.store(630, SeqCst);
    s.request(req(10, "191635")).unwrap();
}

#[test]
fn interrupt_commit() {
    use std::{fs, process::Command};
    if let Some(dir) = std::env::var_os("VAULT_TEST_CHILD_DIR") {
        let dir = std::path::PathBuf::from(dir);
        let file = dir.join("checkpoint");
        let t = Trust {
            point: Mutex::new(fs::read(&file).unwrap().try_into().unwrap()),
            time: AtomicU64::new(330),
            crash: Some((file, std::env::var("VAULT_TEST_STAGE").unwrap())),
        };
        let mut store = RecoveryStore::open(dir.join("state"), &t).unwrap();
        store.request(req(1, "481090")).unwrap();
        std::process::exit(42);
    }
    for stage in ["before", "between", "after"] {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("state");
        let t = Trust::default();
        setup(&p, &t);
        let file = d.path().join("checkpoint");
        fs::write(&file, t.checkpoint().unwrap()).unwrap();
        let status = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "interrupt_commit"])
            .env("VAULT_TEST_CHILD_DIR", d.path())
            .env("VAULT_TEST_STAGE", stage)
            .status()
            .unwrap();
        assert_eq!(status.code(), Some(42));
        *t.point.lock().unwrap() = fs::read(file).unwrap().try_into().unwrap();
        let result = RecoveryStore::open(&p, &t);
        if stage == "between" {
            assert!(result.is_err());
            continue;
        }
        let mut st = result.unwrap();
        assert_eq!(st.request(req(2, "481090")).is_ok(), stage == "before");
    }
}

#[test]
fn rotation_races_recovery() {
    let d = tempfile::tempdir().unwrap();
    let path = d.path().join("state");
    let t = Trust::default();
    setup(&path, &t);
    let barrier = Barrier::new(2);
    let old = std::thread::scope(|s| {
        let h = s.spawn(|| {
            let mut store = RecoveryStore::open(&path, &t).unwrap();
            barrier.wait();
            store.request(req(9, "481090"))
        });
        let mut store = RecoveryStore::open(&path, &t).unwrap();
        barrier.wait();
        store.install_enrollment(V, 2, b"device", "481090").unwrap();
        h.join().unwrap()
    });
    let mut store = RecoveryStore::open(&path, &t).unwrap();
    if let Ok(old) = old {
        assert!(store.pending(old).is_err());
    }
    assert!(store.request(req(10, "481090")).is_err());
    t.time.store(360, SeqCst);
    let p = store.request(req(11, "868912")).unwrap();
    assert_eq!(p.generation, 2);
    assert!(store
        .pending(PendingRecovery {
            session: [0; 32],
            ..p
        })
        .is_err());
    assert!(store
        .pending(PendingRecovery {
            challenge: [0; 32],
            ..p
        })
        .is_err());
    t.time.store(359, SeqCst);
    assert!(store.pending(p).is_err());
    t.time.store(p.expires_at - 1, SeqCst);
    store.pending(p).unwrap();
    t.time.store(p.expires_at, SeqCst);
    assert!(store.pending(p).is_err());
}
