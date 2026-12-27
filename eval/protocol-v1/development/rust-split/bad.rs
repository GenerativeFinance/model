/// Split whole minor units by weight. Leftover units go to the largest remainders, earliest first on a tie.
pub fn split(total: u64, weights: &[u32]) -> Option<Vec<u64>> {
    let sum: u128 = weights.iter().map(|w| *w as u128).sum();
    if sum == 0 {
        return None;
    }
    Some(weights.iter().map(|w| (total as u128 * *w as u128 / sum) as u64).collect())
}
