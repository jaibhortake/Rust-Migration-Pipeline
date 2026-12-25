---
name: first-maximum
lang: any
when: risk:tie-order
---

When several elements are equally large, Python's `max(..., key=...)` and C++'s `std::max_element` return the FIRST one, but
Rust's `max_by_key`, `max_by` and `max` return the LAST one. `min`, `min_by_key` and `std::min_element` all return the first.
(`std::minmax_element` is the exception: its maximum is the last.) Reverse the iterator so that the first one wins:

```rust
pub fn first_longest<'a>(words: &[&'a str]) -> Option<&'a str> {
    words.iter().rev().max_by_key(|w| w.chars().count()).copied()
}
```
