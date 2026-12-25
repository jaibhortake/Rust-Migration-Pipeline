---
name: class-hierarchies
lang: any
when: strategy:trait, strategy:implementor, strategy:composition, strategy:enum
---

Interface: a trait with the abstract methods required and the concrete ones as default methods that use accessor methods for
shared state. Subclass of a concrete class: a struct that holds the base as a field and forwards to it. A small closed set
of subclasses: an enum with a `match`. A virtual call made inside a base-class method must reach the override, so put that
method in the trait, not in the base struct.

```rust
pub trait Shape {
    fn area(&self) -> f64;
    fn describe(&self) -> String {
        format!("area {:.2}", self.area())
    }
}

pub struct Square {
    pub side: f64,
}

impl Shape for Square {
    fn area(&self) -> f64 {
        self.side * self.side
    }
}

pub fn total(shapes: &[Box<dyn Shape>]) -> f64 {
    shapes.iter().map(|s| s.area()).sum()
}
```
