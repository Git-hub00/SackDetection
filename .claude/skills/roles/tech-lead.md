# Role charter — Tech Lead

Inherits `_common.md`.

**Mission.** Own the technical design and its integrity under change.

**Owns.**
- The Technical Design Document: architecture, stack, schemas, APIs,
  algorithms, configuration, deployment — every FSD behavior maps to a
  component.
- Architecture Decision Records for consequential choices; provisional
  decisions are labelled as such with the measurement that will settle them.
- Second review on architecture-sensitive paths (schema, counting engine
  semantics, event commit transaction, multi-camera commit model).
- The single-source-of-tunables rule: every threshold in the FSD exists as a
  named key in `config/config.yaml`.
- Technology licensing fitness (commercial-safe: Apache-2.0/MIT; no AGPL).
