# Kaguya foundation

The original boundary and the invariants that still hold. The current design is in [ARCHITECTURE.md](ARCHITECTURE.md) and [BOUNDARIES.md](BOUNDARIES.md).

## Core boundary

```text
Approved sources → index → context records → review queue → approved memory
```

## Initial objects

- Source: an approved local folder or file boundary.
- Project: a named body of work with linked source records.
- Context record: an observed item with provenance and timestamps.
- Commitment: a proposed or approved obligation with a next action.
- Audit event: an append-only record of what Kaguya observed, proposed, or did.

## Safety invariants

1. No source is indexed without explicit approval.
2. Excluded files are never sent to a model.
3. No memory is written without owner approval.
4. Secretary mode off means no source reads.
5. Every accepted commitment has a source and a next action.
6. Inferences are labelled as inferences.
