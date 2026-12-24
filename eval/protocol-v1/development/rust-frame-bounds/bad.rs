/// Return `len` bytes at `offset`, or nothing when the range leaves the buffer. Both values come from the peer.
pub fn frame(buffer: &[u8], offset: usize, len: usize) -> Option<&[u8]> {
    let end = offset.wrapping_add(len);
    if end > buffer.len() {
        return None;
    }
    Some(&buffer[offset..end])
}
