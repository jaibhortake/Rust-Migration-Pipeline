---
name: linked-structures
lang: cpp
when: risk:manual-memory, risk:pointer-arith
---

Keep nodes in a `Vec` and link them by index; `Option<usize>` replaces the nullable pointer. This handles doubly linked and
cyclic structures without `unsafe` or `Rc<RefCell<..>>`. A singly linked list can use `Option<Box<Node>>`, but drop a long
one iteratively. `delete` is simply the end of ownership.

```rust
#[derive(Debug)]
struct Node {
    value: i64,
    next: Option<usize>,
}

#[derive(Debug, Default)]
pub struct List {
    nodes: Vec<Node>,
    head: Option<usize>,
}

impl List {
    pub fn push_front(&mut self, value: i64) {
        self.nodes.push(Node { value, next: self.head });
        self.head = Some(self.nodes.len() - 1);
    }

    pub fn iter(&self) -> impl Iterator<Item = i64> + '_ {
        std::iter::successors(self.head, |&i| self.nodes[i].next).map(|i| self.nodes[i].value)
    }
}
```
