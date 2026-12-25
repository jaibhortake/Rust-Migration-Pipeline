---
name: args-and-files
lang: any
when: channel:args, channel:files
---

Arguments: `std::env::args().nth(1)` is Python's `sys.argv[1]` and C++'s `argv[1]`; element 0 is the program in all three.
Files: keep the same relative paths and the same bytes, including whether the last line ends with a newline. Python's text
mode turns `\r\n` into `\n` when reading. Flush (or drop) a `BufWriter` before the process exits: `std::process::exit`
does not run destructors, so buffered output would be lost.

```rust
use std::fs;
use std::io::{self, BufWriter, Write};

pub fn read_lines(path: &str) -> io::Result<Vec<String>> {
    Ok(fs::read_to_string(path)?.lines().map(str::to_owned).collect())
}

pub fn write_lines(path: &str, lines: &[String]) -> io::Result<()> {
    let mut f = BufWriter::new(fs::File::create(path)?);
    for l in lines {
        writeln!(f, "{l}")?;
    }
    f.flush()
}
```
