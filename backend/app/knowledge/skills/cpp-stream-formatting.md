---
name: cpp-stream-formatting
lang: cpp
when: risk:cout-float, risk:iomanip, risk:printf, lib:iomanip, lib:iostream
---

`cout << double` prints 6 significant digits with trailing zeros removed (`%g`), not `{}`. `std::fixed` with
`setprecision(n)` is `{:.n}`; both stay set for the rest of the stream, while `setw` applies to one item only. `bool` prints
as 1/0 unless `boolalpha` is set. `%5d` is `{:5}`, `%-5s` is `{:<5}`, `%05d` is `{:05}`.

```rust
pub fn cout_f64(x: f64) -> String {
    if x == 0.0 {
        return if x.is_sign_negative() { "-0".into() } else { "0".into() };
    }
    if !x.is_finite() {
        return if x.is_nan() { "nan".into() } else if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let trim = |s: String| if s.contains('.') { s.trim_end_matches('0').trim_end_matches('.').to_string() } else { s };
    let sci = format!("{x:.5e}");
    let (mantissa, exp) = sci.split_once('e').unwrap_or((&sci, "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if (-4..6).contains(&exp) {
        trim(format!("{x:.*}", (5 - exp) as usize))
    } else {
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{}e{sign}{:02}", trim(mantissa.to_string()), exp.abs())
    }
}
```
