---
name: python-number-parsing
lang: python
when: risk:int-parse
---

`int(s)` and `float(s)` accept more than Rust's `parse`: spaces and line breaks around the number, single underscores between digits
(`1_000`) and, for `int`, any number of digits. `int("3.5")` and `int("")` raise ValueError. The message is
`invalid literal for int() with base 10: '3.5'`, with the text as `repr` shows it; it matters only if the program prints it.
Text from `input()` has no trailing newline, but a `\r` stays.

```rust
/// Removes what Python ignores; None where Python would raise ValueError because of an underscore.
fn clean(s: &str) -> Option<String> {
    let t = s.trim();
    let bytes = t.as_bytes();
    let digit = |i: Option<usize>| i.and_then(|i| bytes.get(i)).is_some_and(u8::is_ascii_digit);
    for (i, _) in t.match_indices('_') {
        if !digit(i.checked_sub(1)) || !digit(Some(i + 1)) {
            return None;
        }
    }
    Some(t.replace('_', ""))
}

/// `int(s)`; None is ValueError. Use BigInt instead of i128 where values can be larger.
pub fn py_int(s: &str) -> Option<i128> {
    clean(s)?.parse().ok()
}

/// `float(s)`; None is ValueError. "inf", "nan" and "1e5" are fine in both languages.
pub fn py_float_from(s: &str) -> Option<f64> {
    clean(s)?.parse().ok()
}
```
