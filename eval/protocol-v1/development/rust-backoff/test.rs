#[test]
fn doubles_then_holds_at_the_cap() {
    let delays: Vec<u64> = (0..5).map(|n| subject::delay_ms(n, 100, 1_000)).collect();
    assert_eq!(delays, [100, 200, 400, 800, 1_000]);
}

#[test]
fn never_falls_after_many_attempts() {
    for attempt in 4..200 {
        assert_eq!(subject::delay_ms(attempt, 100, 1_000), 1_000, "attempt {attempt}");
    }
}
