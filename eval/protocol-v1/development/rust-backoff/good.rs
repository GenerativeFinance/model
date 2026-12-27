/// Delay before a retry: base doubled per attempt, never above the cap.
pub fn delay_ms(attempt: u32, base: u64, cap: u64) -> u64 {
    let factor = 1u64.checked_shl(attempt).unwrap_or(u64::MAX);
    base.saturating_mul(factor).min(cap)
}
