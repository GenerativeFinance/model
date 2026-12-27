/// Split whole minor units by weight. Leftover units go to the largest remainders, earliest first on a tie.
pub fn split(total: u64, weights: &[u32]) -> Option<Vec<u64>> {
    let sum: u128 = weights.iter().map(|w| *w as u128).sum();
    if sum == 0 {
        return None;
    }
    let exact: Vec<(u128, u128)> =
        weights.iter().map(|w| (total as u128 * *w as u128 / sum, total as u128 * *w as u128 % sum)).collect();
    let mut parts: Vec<u64> = exact.iter().map(|(whole, _)| *whole as u64).collect();
    let mut order: Vec<usize> = (0..weights.len()).collect();
    order.sort_by_key(|i| (std::cmp::Reverse(exact[*i].1), *i));
    let left = total - parts.iter().sum::<u64>();
    for i in order.into_iter().take(left as usize) {
        parts[i] += 1;
    }
    Some(parts)
}
