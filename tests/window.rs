use recovery_id::totp_verification::verify_totp;

#[test]
fn code_at_step_one_has_a_bounded_window() {
    let seed = b"12345678901234567890";
    for t in [0, 29, 30, 59, 60, 89] {
        assert_eq!(verify_totp(seed, "287082", t).unwrap(), Some(1));
    }
    assert_eq!(verify_totp(seed, "287082", 90).unwrap(), None);
    assert_eq!(verify_totp(seed, "287082", u64::MAX).unwrap(), None);
}
