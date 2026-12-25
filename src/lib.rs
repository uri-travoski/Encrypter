//! A deliberately small identifier wrapper. Acceptance only requires an
//! ASCII at sign; the original UTF-8 string is retained unchanged.

#[cfg(feature = "service")]
pub mod durable;
#[cfg(feature = "service")]
pub mod enrollment;

use std::fmt;

#[derive(Clone, Eq, PartialEq)]
pub struct RecoveryId(String);

impl RecoveryId {
    /// Creates an identifier if `value` contains at least one ASCII `@`.
    pub fn new(value: impl Into<String>) -> Result<Self, RecoveryIdError> {
        let value = value.into();
        if value.as_bytes().contains(&b'@') {
            Ok(Self(value))
        } else {
            Err(RecoveryIdError)
        }
    }

    /// Returns the exact string provided at construction.
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<&str> for RecoveryId {
    type Error = RecoveryIdError;

    fn try_from(value: &str) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl TryFrom<String> for RecoveryId {
    type Error = RecoveryIdError;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl fmt::Debug for RecoveryId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("RecoveryId([REDACTED])")
    }
}

#[derive(Clone, Copy, Eq, PartialEq)]
pub struct RecoveryIdError;

impl fmt::Debug for RecoveryIdError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("RecoveryIdError([REDACTED])")
    }
}

impl fmt::Display for RecoveryIdError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("invalid recovery identifier")
    }
}

impl std::error::Error for RecoveryIdError {}

/// Server-side TOTP verification helpers.
pub mod totp_verification {
    use std::fmt;
    use totp_rs::{Algorithm, Builder};

    const PERIOD_SECONDS: u64 = 30;

    /// A configuration error. Its formatting never includes secret material.
    #[derive(Clone, Copy, Eq, PartialEq)]
    pub struct TotpVerificationError;

    impl fmt::Debug for TotpVerificationError {
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("TotpVerificationError([REDACTED])")
        }
    }

    impl fmt::Display for TotpVerificationError {
        fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("invalid TOTP configuration")
        }
    }

    impl std::error::Error for TotpVerificationError {}

    /// Verifies a six-digit ASCII TOTP and returns its matched counter step.
    /// The caller must atomically reject steps already used for this account.
    /// Times too close to `u64::MAX` are rejected to avoid overflow in the
    /// library's future-skew calculation.
    pub fn verify_totp(
        secret: &[u8],
        code: &str,
        unix_time_seconds: u64,
    ) -> Result<Option<u64>, TotpVerificationError> {
        if code.len() != 6 || !code.as_bytes().iter().all(u8::is_ascii_digit) {
            return Ok(None);
        }

        // Totp::check evaluates (origin + skew) * period internally.
        if unix_time_seconds > u64::MAX - PERIOD_SECONDS * 2 {
            return Ok(None);
        }

        let totp = Builder::new()
            .with_algorithm(Algorithm::SHA1)
            .with_digits(6)
            .with_skew(1)
            .with_step_duration(PERIOD_SECONDS)
            .with_secret(secret.to_vec())
            .build()
            .map_err(|_| TotpVerificationError)?;

        Ok(totp.check(code, unix_time_seconds))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_at_alone_and_preserves_input_exactly() {
        for input in ["@", "  @  ", "MiXeD@Case", "a@@b", "猫@例え", "\n@\t"] {
            let id = RecoveryId::try_from(input).unwrap();
            assert_eq!(id.as_str().as_bytes(), input.as_bytes());
        }
    }

    #[test]
    fn rejects_inputs_without_ascii_at() {
        for input in ["", "plain", "  name?  ", "＠", "🙂"] {
            assert!(RecoveryId::try_from(input).is_err(), "accepted {input:?}");
        }
    }

    #[test]
    fn debug_and_error_output_do_not_reveal_input() {
        let secret = "private-秘密@example";
        let id = RecoveryId::try_from(secret).unwrap();
        assert_eq!(format!("{id:?}"), "RecoveryId([REDACTED])");
        let err = RecoveryId::try_from("private-秘密").unwrap_err();
        assert_eq!(format!("{err:?}"), "RecoveryIdError([REDACTED])");
        assert_eq!(err.to_string(), "invalid recovery identifier");
        assert!(!format!("{err:?}").contains("private"));
    }

    #[test]
    fn rfc_6238_sha1_truncated_vectors_match_and_return_step() {
        let secret = b"12345678901234567890";
        for (time, expected) in [
            (59, "287082"),
            (1_111_111_109, "081804"),
            (1_111_111_111, "050471"),
            (1_234_567_890, "005924"),
            (2_000_000_000, "279037"),
            (20_000_000_000, "353130"),
        ] {
            assert_eq!(
                totp_verification::verify_totp(secret, expected, time).unwrap(),
                Some(time / 30)
            );
        }
    }

    #[test]
    fn totp_accepts_one_step_skew_and_returns_matched_step() {
        use totp_rs::{Algorithm, Builder};
        let secret = b"skew test secret";
        let totp = Builder::new()
            .with_algorithm(Algorithm::SHA1)
            .with_digits(6)
            .with_skew(0)
            .with_step_duration(30)
            .with_secret(secret.to_vec())
            .build()
            .unwrap();
        let prior_code = totp.generate(30).to_string();
        let next_code = totp.generate(90).to_string();
        assert_eq!(
            totp_verification::verify_totp(secret, &prior_code, 60).unwrap(),
            Some(1)
        );
        assert_eq!(
            totp_verification::verify_totp(secret, &next_code, 60).unwrap(),
            Some(3)
        );
    }

    #[test]
    fn totp_rejects_malformed_codes_and_extreme_time() {
        for code in ["", "12345", "1234567", "１２３４５６", "12a456", " 12345"] {
            assert_eq!(
                totp_verification::verify_totp(b"secret", code, 60).unwrap(),
                None
            );
        }
        assert_eq!(
            totp_verification::verify_totp(b"secret", "000000", u64::MAX).unwrap(),
            None
        );
    }
}
