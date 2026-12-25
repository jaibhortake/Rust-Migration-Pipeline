---
name: errors-as-values
lang: any
when: risk:exceptions, strategy:error, lib:stdexcept, lib:exception
---

One error enum per module, `Display` text identical to the original message, `Result` at every function that can raise or
throw, `?` to propagate, and one `match` where the original catches. Do not turn an expected error into a panic. State
changed before the original raised must also be changed before returning `Err`.

```rust
use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum AccountError {
    Insufficient { needed: i64 },
}

impl fmt::Display for AccountError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Insufficient { needed } => write!(f, "short by {needed}"),
        }
    }
}

impl std::error::Error for AccountError {}
```
