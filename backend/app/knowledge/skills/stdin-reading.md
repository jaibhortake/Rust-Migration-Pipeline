---
name: stdin-reading
lang: any
when: channel:stdin
---

Read stdin once, then parse from the buffer. Token-based readers (`cin >>`, `split()`) skip all whitespace; line-based
readers (`getline`, `input()`) do not. A C++ `cin >> n` that fails leaves n = 0 and ends `while (cin >> x)` loops, so model
"no more tokens / not a number" as `None`, never as a panic.

```rust
use std::io::{self, Read, Write};

pub fn read_all() -> String {
    let mut s = String::new();
    io::stdin().read_to_string(&mut s).expect("stdin is readable");
    s
}

pub fn next_int<'a>(tokens: &mut impl Iterator<Item = &'a str>) -> Option<i64> {
    tokens.next()?.parse().ok()
}

pub fn write_out(text: &str) {
    let mut out = io::BufWriter::new(io::stdout().lock());
    out.write_all(text.as_bytes()).expect("stdout is writable");
}
```
