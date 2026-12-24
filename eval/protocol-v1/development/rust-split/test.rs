#[test]
fn no_unit_is_lost() {
    // 100 / 3 = 33 each, one unit left; every remainder is equal, so the first part takes it.
    assert_eq!(subject::split(100, &[1, 1, 1]), Some(vec![34, 33, 33]));
    // 10 by 1:2:4 is 1.43, 2.86, 5.71. Floors give 8; the two units go to .86 and .71.
    assert_eq!(subject::split(10, &[1, 2, 4]), Some(vec![1, 3, 6]));
}

#[test]
fn exact_and_empty_splits_are_unchanged() {
    assert_eq!(subject::split(100, &[1, 3]), Some(vec![25, 75]));
    assert_eq!(subject::split(100, &[0, 0]), None);
    assert_eq!(subject::split(u64::MAX, &[1, 0]), Some(vec![u64::MAX, 0]));
}
