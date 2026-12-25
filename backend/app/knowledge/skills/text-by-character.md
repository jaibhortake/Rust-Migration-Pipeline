---
name: text-by-character
lang: python
when: risk:str-index
---

Python indexes text by code point. Collect `Vec<char>` once when code indexes, slices or reverses; `len(s)` is
`s.chars().count()`. Slices past the end are clipped, never an error, and negative indexes count from the end.

```rust
pub fn slice(chars: &[char], start: i64, end: i64) -> String {
    let n = chars.len() as i64;
    let fix = |i: i64| (if i < 0 { i + n } else { i }).clamp(0, n) as usize;
    let (a, b) = (fix(start), fix(end));
    if a < b { chars[a..b].iter().collect() } else { String::new() }
}
```
