---
name: cpp-formatted-input
lang: cpp
when: risk:cin-extract
---

`cin >> x` is not "take the next word and parse it". It reads only the characters that fit the type and leaves the rest for the next
read: from `3.14`, `cin >> n` gives 3 and the next `cin >> n` fails on `.14`. When nothing fits (`abc`), x becomes 0 and the stream
fails; when the number is too large, x becomes the limit of its type and the stream fails; at the end of the input x keeps its old
value. After a failure every later `>>` and `getline` does nothing until `cin.clear()`. Use this reader; pass the variable's current
value as `old`, and the limits of its C++ type (`int`: i32::MIN and i32::MAX).

```rust
use std::io::Read;

pub struct Cin {
    buf: Vec<u8>,
    pos: usize,
    /// What `if (cin)` and `while (cin >> x)` test. `cin.clear()` is `ok = true`.
    pub ok: bool,
}

impl Cin {
    pub fn new() -> Self {
        let mut buf = Vec::new();
        std::io::stdin().read_to_end(&mut buf).expect("stdin is readable");
        Cin { buf, pos: 0, ok: true }
    }

    fn peek(&self) -> Option<u8> {
        self.buf.get(self.pos).copied()
    }

    /// Skips white space. False when the stream has failed or nothing is left.
    fn start(&mut self) -> bool {
        while self.ok && self.peek().is_some_and(|c| c == 0x0b || c.is_ascii_whitespace()) {
            self.pos += 1;
        }
        self.ok = self.ok && self.pos < self.buf.len();
        self.ok
    }

    /// `cin >> integer`
    pub fn int(&mut self, old: i64, min: i64, max: i64) -> i64 {
        if !self.start() {
            return old;
        }
        let negative = self.peek() == Some(b'-');
        if matches!(self.peek(), Some(b'-' | b'+')) {
            self.pos += 1;
        }
        let (mut v, mut digits) = (0i128, false);
        while let Some(c @ b'0'..=b'9') = self.peek() {
            v = (v * 10 + i128::from(c - b'0')).min(1 << 100);
            digits = true;
            self.pos += 1;
        }
        let v = if negative { -v } else { v };
        self.ok = digits && v >= i128::from(min) && v <= i128::from(max);
        v.clamp(i128::from(min), i128::from(max)) as i64
    }

    /// `cin >> double`
    pub fn double(&mut self, old: f64) -> f64 {
        if !self.start() {
            return old;
        }
        let (from, mut dot, mut exp, mut digits) = (self.pos, false, false, false);
        while let Some(c) = self.peek() {
            match c {
                b'0'..=b'9' => digits = true,
                b'+' | b'-' if self.pos == from || matches!(self.buf[self.pos - 1], b'e' | b'E') => {}
                b'.' if !dot && !exp => dot = true,
                b'e' | b'E' if digits && !exp => exp = true,
                _ => break,
            }
            self.pos += 1;
        }
        let text = std::str::from_utf8(&self.buf[from..self.pos]).unwrap_or("");
        let v = text.parse::<f64>().unwrap_or(f64::NAN);
        self.ok = v.is_finite();
        if v.is_nan() { 0.0 } else { v.clamp(f64::MIN, f64::MAX) }
    }

    /// `cin >> string`; None: the variable keeps its value
    pub fn word(&mut self) -> Option<String> {
        if !self.start() {
            return None;
        }
        let from = self.pos;
        while self.peek().is_some_and(|c| c != 0x0b && !c.is_ascii_whitespace()) {
            self.pos += 1;
        }
        Some(String::from_utf8_lossy(&self.buf[from..self.pos]).into_owned())
    }

    /// `cin >> char`; None: the variable keeps its value
    pub fn char(&mut self) -> Option<u8> {
        let c = if self.start() { self.peek() } else { None };
        self.pos += usize::from(c.is_some());
        c
    }

    /// `getline(cin, line)`; after `cin >> x` it returns the rest of the same line
    pub fn line(&mut self) -> Option<String> {
        self.ok = self.ok && self.pos < self.buf.len();
        if !self.ok {
            return None;
        }
        let rest = &self.buf[self.pos..];
        let n = rest.iter().position(|&c| c == b'\n').unwrap_or(rest.len());
        let text = String::from_utf8_lossy(&rest[..n]).into_owned();
        self.pos = (self.pos + n + 1).min(self.buf.len());
        Some(text)
    }
}
```
