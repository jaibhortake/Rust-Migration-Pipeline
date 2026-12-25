---
name: cpp-integers
lang: cpp
when: always
---

Unsigned arithmetic wraps in C++ and panics in this crate (overflow-checks are on): where the original relies on wrapping
(hashes, checksums, `size - 1` on an empty container) write `wrapping_add`, `wrapping_mul`, `wrapping_sub`. Narrowing
conversions are `as`. `/` and `%` truncate in both languages. `char` is a byte: use `u8` and `b'a'`. A comparison between
signed and unsigned converts the signed side to unsigned in C++.

```rust
pub fn djb2(s: &str) -> u32 {
    s.bytes().fold(5381u32, |h, b| h.wrapping_mul(33).wrapping_add(u32::from(b)))
}
```
