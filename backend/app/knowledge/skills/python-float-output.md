---
name: python-float-output
lang: python
when: risk:float-print, risk:round
---

`print(x)` and `str(x)` on a float use the shortest text that round-trips, always with `.0` or an exponent; `{}` in Rust
prints `1` for `1.0` and never uses an exponent. `round(x)` rounds halves to even. `f"{x:.2f}"` equals `{:.2}`.

```rust
pub fn py_float(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let exp: i32 = if x == 0.0 { 0 } else { format!("{x:e}").rsplit('e').next().and_then(|e| e.parse().ok()).unwrap_or(0) };
    if (-4..16).contains(&exp) {
        let s = format!("{x}");
        return if s.contains('.') { s } else { s + ".0" };
    }
    let s = format!("{x:e}");
    let (mantissa, _) = s.split_once('e').unwrap_or((&s, "0"));
    let sign = if exp < 0 { '-' } else { '+' };
    format!("{mantissa}e{sign}{:02}", exp.abs())
}

pub fn round_half_even(x: f64) -> f64 {
    x.round_ties_even()
}
```
