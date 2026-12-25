---
name: python-dict-order
lang: python
when: risk:dict-order, risk:set-order, lib:collections
---

A dict iterates in insertion order, and updating an existing key keeps its position. `HashMap` has no order and `BTreeMap`
sorts, so neither matches when the order reaches the output. `Counter.most_common` sorts by count and keeps insertion order
for ties: use a stable `sort_by`.

```rust
use std::collections::HashMap;
use std::hash::Hash;

#[derive(Debug, Clone)]
pub struct OrderedMap<K, V> {
    entries: Vec<(K, V)>,
    index: HashMap<K, usize>,
}

impl<K: Eq + Hash + Clone, V> OrderedMap<K, V> {
    pub fn new() -> Self {
        Self { entries: Vec::new(), index: HashMap::new() }
    }

    pub fn entry_or_insert(&mut self, key: K, default: V) -> &mut V {
        let i = *self.index.entry(key.clone()).or_insert_with(|| {
            self.entries.push((key, default));
            self.entries.len() - 1
        });
        &mut self.entries[i].1
    }

    pub fn iter(&self) -> impl Iterator<Item = &(K, V)> {
        self.entries.iter()
    }
}
```
