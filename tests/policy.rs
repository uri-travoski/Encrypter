use recovery_id::totp_verification::verify_totp;
use recovery_id::RecoveryId;
use std::collections::HashMap;
use totp_rs::{Algorithm, Builder};

struct Entry {
    id: RecoveryId,
    seed: Vec<u8>,
    last: u64,
    failures: u8,
    locked_until: u64,
}
#[derive(Default)]
struct Model {
    vaults: HashMap<String, Entry>,
}

impl Model {
    fn enroll(&mut self, id: &str, vault: &str, seed: &[u8], code: &str, now: u64) -> bool {
        let Ok(id) = RecoveryId::new(id) else {
            return false;
        };
        if self.vaults.contains_key(vault) {
            return false;
        }
        let Some(step) = verify_totp(seed, code, now).ok().flatten() else {
            return false;
        };
        self.vaults.insert(
            vault.into(),
            Entry {
                id,
                seed: seed.into(),
                last: step,
                failures: 0,
                locked_until: 0,
            },
        );
        true
    }
    fn verify(&mut self, id: &str, vault: &str, code: &str, now: u64) -> bool {
        let Some(e) = self.vaults.get_mut(vault) else {
            return false;
        };
        if now < e.locked_until {
            return false;
        }
        let step = if id == e.id.as_str() {
            verify_totp(&e.seed, code, now).ok().flatten()
        } else {
            None
        };
        if let Some(step) = step.filter(|s| *s > e.last) {
            e.last = step;
            e.failures = 0;
            return true;
        }
        e.failures += 1;
        if e.failures >= 5 {
            e.failures = 0;
            e.locked_until = now.saturating_add(300);
        }
        false
    }
}

fn code(seed: &[u8], time: u64) -> String {
    Builder::new()
        .with_algorithm(Algorithm::SHA1)
        .with_digits(6)
        .with_skew(1)
        .with_step_duration(30)
        .with_secret(seed.to_vec())
        .build()
        .unwrap()
        .generate(time)
        .to_string()
}

#[test]
fn enrollment_consumes_step_and_replay_is_rejected() {
    let seed = b"synthetic enrollment seed";
    let mut m = Model::default();
    assert!(m.enroll("User@Example", "vault-a", seed, &code(seed, 300), 300));
    assert!(!m.verify("User@Example", "vault-a", &code(seed, 300), 300));
    assert!(m.verify("User@Example", "vault-a", &code(seed, 330), 330));
}

#[test]
fn cooldown_is_five_minutes_and_isolated_by_vault() {
    let (a, b) = (b"synthetic seed A", b"synthetic seed B");
    let mut m = Model::default();
    assert!(m.enroll("alice@x", "a", a, &code(a, 300), 300));
    assert!(m.enroll("bob@x", "b", b, &code(b, 300), 300));
    for _ in 0..5 {
        assert!(!m.verify("alice@x", "a", "bad!", 301));
    }
    assert!(!m.verify("alice@x", "a", &code(a, 330), 330));
    assert!(m.verify("bob@x", "b", &code(b, 330), 330));
    assert!(m.verify("alice@x", "a", &code(a, 600), 601));
}

#[test]
fn identifier_binding_preserves_case() {
    let seed = b"synthetic case seed";
    let mut m = Model::default();
    assert!(m.enroll("User@Example", "vault", seed, &code(seed, 300), 300));
    assert!(!m.verify("user@example", "vault", &code(seed, 330), 330));
    assert!(m.verify("User@Example", "vault", &code(seed, 330), 330));
}

#[test]
fn enrollment_requires_valid_id_and_cannot_replace_an_existing_vault() {
    let seed = b"synthetic enrollment seed";
    let mut m = Model::default();
    let initial = code(seed, 300);
    assert!(!m.enroll("invalid", "a", seed, &initial, 300));
    assert!(m.enroll("@", "a", seed, &initial, 300));
    assert!(!m.enroll("other@", "a", seed, &initial, 300));
    assert!(m.verify("@", "a", &code(seed, 330), 330));
    assert!(!m.verify("@", "a", &code(seed, 330), 330));
}

#[test]
fn repeated_cooldowns_do_not_overflow() {
    let seed = b"synthetic enrollment seed";
    let mut m = Model::default();
    assert!(m.enroll("@", "a", seed, &code(seed, 300), 300));
    for i in 1..=300 {
        assert!(!m.verify("@", "a", "bad", 300 + i * 300));
    }
    assert!(!m.verify("@", "a", &code(seed, 90599), 90599));
    assert!(m.verify("@", "a", &code(seed, 90600), 90600));
}
