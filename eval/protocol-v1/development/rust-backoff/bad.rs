/// Delay before a retry: base doubled per attempt, never above the cap.
pub fn delay_ms(attempt: u32, base: u64, cap: u64) -> u64 {
    base.wrapping_shl(attempt).min(cap)
}
