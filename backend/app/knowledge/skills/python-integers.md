---
name: python-integers
lang: python
when: risk:floor-div, risk:modulo, risk:big-int
---

Python `//` rounds toward negative infinity and `%` takes the sign of the DIVISOR. `div_euclid`/`rem_euclid` agree with
that only for positive divisors. When the divisor can be negative use these. Division by zero raises in Python: check it
where the original catches it. Arithmetic overflow panics in this crate (overflow-checks are on), so use `i128` or `BigInt`
where values can grow.

```rust
pub fn floor_div(a: i64, b: i64) -> i64 {
    let q = a / b;
    if a % b != 0 && (a < 0) != (b < 0) { q - 1 } else { q }
}

pub fn floor_mod(a: i64, b: i64) -> i64 {
    a - floor_div(a, b) * b
}
```
