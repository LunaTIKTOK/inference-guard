# Native inference guard

This port runs the asynchronous routing state machine in Rust. It adds no Python
dependency. Provider transport is a trusted adapter supplied by the application;
this branch does not replace the stable Python HTTP client.

```sh
cargo test --locked --manifest-path native/Cargo.toml --all-targets
cargo run --locked --manifest-path native/Cargo.toml --example fault_drill
```

The example uses two decision-compatible synthetic providers. One hangs; the
other returns JSON whose integer amount must match an independent fixture.
The test suite covers routing admission, capacity, cooldown, strict output
parsing, terminal outcomes, and the total deadline.

## Cross-runtime loopback check

From the repo root, with Python's `http` extra installed:

```sh
cargo build --locked --manifest-path native/Cargo.toml --example loopback_parity
PYTHONPATH=. python native/parity/run.py native/target/debug/examples/loopback_parity
```

Both routers see the same synthetic loopback responses. The check compares
the final decision, validated value, ordered attempt codes, and requests that
actually reached the server. Eighteen cases cover common provider failures and
one explicit application contract: a JSON object with exactly one key,
`value`, whose value is the integer 35. The same 64-byte output cap applies
to both routers. The cases cover duplicate versus equivalent escaped keys,
float/exponent spellings, other value types, and the exact byte boundary.
Refusal and denial must not dispatch a fallback. This is not a general claim
that the runtimes parse every JSON number identically. The native example uses a deliberately loopback-only fixture
transport, not a reusable HTTP client. This demonstrates scenario parity,
not cancellation parity at the transport boundary or speed under load.

## Scope and tradeoffs

- Route names are individually allowed and each route declares its supported
  contract. Local concurrency is bounded with a semaphore per route. Provider
  aliases do not share a quota, and process replicas do not share local state.
- The router aborts its local Tokio task when the request ends or times out.
  This cannot retract work the provider already accepted. Adapters must yield,
  disable their own retries when hard call limits matter, and never perform
  side effects that this router could duplicate.
- A result must be a bounded JSON object without duplicate keys or non-finite
  numbers and pass the supplied check. The check must be fast and trusted.
  In unwind-enabled builds a validator panic returns Internal; the process panic
  hook still runs. Aborting builds cannot recover. Rust and Python do not have
  identical JSON number and depth behavior; pin and test the numeric bounds of
  the particular acceptance contract before cross-runtime migration.
- Slot release is tied to the lifetime of the local task. The trace's dispatch
  flag means the task was admitted and launched locally, not that bytes reached
  a provider. Runtime scheduling, provider transport, and output truth are not
  formally verified. The timeout orders observations, not remote events:
  a terminal result must have been published to this router before its timer
  selects fallback. No measured performance claim against the Python client.
- Before migrating production traffic, use the same real HTTP adapter, measured
  workloads, error budget, and replay fixtures. Compare correct on-time
  completions, cost per accepted result, and p95/p99 latency under bursts and
  correlated outages. Keep the Python entry point until parity is established.
