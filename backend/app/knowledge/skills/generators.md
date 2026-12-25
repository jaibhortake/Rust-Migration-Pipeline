---
name: generators
lang: python
when: risk:generator
---

A generator runs lazily: side effects and exceptions happen while the consumer iterates. When the body has no side effects,
return an iterator chain or a `Vec`. Otherwise write a struct with the local variables as fields and implement `Iterator`.

```rust
pub struct Countdown {
    n: i64,
}

impl Iterator for Countdown {
    type Item = i64;
    fn next(&mut self) -> Option<i64> {
        if self.n <= 0 {
            return None;
        }
        self.n -= 1;
        Some(self.n + 1)
    }
}
```
