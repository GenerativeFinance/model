#[test]
fn returns_a_range_inside_the_buffer() {
    assert_eq!(subject::frame(b"abcd", 1, 2), Some(&b"bc"[..]));
    assert_eq!(subject::frame(b"abcd", 3, 2), None);
}

#[test]
fn a_wrapped_length_is_refused_without_a_panic() {
    assert_eq!(subject::frame(b"abcd", 2, usize::MAX), None);
}
