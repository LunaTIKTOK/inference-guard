# Inference Guard

An inference request can succeed at the transport layer and still produce a result
the workflow must not use. Inference Guard bounds attempts and time, validates
the exact result the caller will receive, and otherwise returns an explicit
failure. It is an embeddable Python library for **non-streaming, read-only
inference**. It never executes model-supplied tools.

## Try it without a provider

Python 3.11+, no keys or network required for this drill:

```sh
python -m examples.fault_drill
```

On the eight fixed synthetic cases, allowing one eligible fallback produces **5/8
valid completions**, versus **1/8** with one attempt. Both policies reject every
invalid result in the drill. This demonstrates the rules, not an uptime estimate,
production SLA, independently observed workload, or claim that fallback improves
every workload. The amount in the fixture is already known; production acceptance
must use a trusted source or a deterministic, meaningful contract.

## Integration

Install the core with `pip install .`, or the optional non-streaming HTTP adapter
with `pip install '.[http]'`. Configure endpoints and route allowlists in trusted
application code, not via user input or model output.

```python
import httpx

from inference_guard import Call, Code, Route, Router
from inference_guard.http import ChatEndpoint

async def extract_invoice(primary_url, backup_url, primary_key, backup_key, source_cents):
    contract = frozenset({"invoice.v1"})
    async with httpx.AsyncClient(
        trust_env=False, transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    ) as client:
        primary = ChatEndpoint(client, primary_url, "primary-model", primary_key)
        backup = ChatEndpoint(client, backup_url, "backup-model", backup_key)
        router = Router([
            Route("primary", contract, primary, timeout_s=0.7, capacity=4),
            Route("backup", contract, backup, timeout_s=0.7, capacity=2),
        ])
        outcome = await router.run(Call(
            prompt="Synthetic invoice: total 8400.00 CAD. Return JSON with amount_cents.",
            contract="invoice.v1",
            allowed_routes=frozenset({"primary", "backup"}),
            accept=lambda value: (
                value.keys() == {"amount_cents"}
                and type(value["amount_cents"]) is int
                and value["amount_cents"] == source_cents
            ),
            deadline_s=1.2,
            max_attempts=2,
        ))
        if outcome.code is not Code.OK:
            return None  # Send to manual review; inspect outcome.attempts.
        return outcome.value
```

Use a long-lived router and client within one event loop in an actual service;
the example scopes them for one call. Only allow an endpoint to receive a given
prompt when that data transfer has already been approved. Contract declarations
do not establish model equivalence or verify legal authority.

## What is enforced

- One monotonic deadline includes all attempts and acceptance. The router does
  not hedge or retry a named route. Injected adapters and transports may retry
  independently unless configured otherwise. Busy routes are skipped, not queued.
- Each named endpoint is called at most once per request, only if explicitly
  allowed and declared compatible. A provider 429 cools down that route in the
  current router from the time the adapter reports it, even if the initiating
  caller stopped waiting. Refusals, denied requests and
  unclassified errors terminate; they are not routed around.
- Ambiguous JSON (duplicate keys, non-finite numbers), oversized output and
  values the caller rejects never count as success. Provider error bodies and
  prompts are not stored in the attempt trace. Returned values are still
  application data and may contain sensitive information.
- Late successful results are not returned. A terminal refusal or denial already
  observed is never reclassified as a timeout. An endpoint may still produce a
  refusal after the router has stopped waiting; the router cannot act on unseen results. If an adapter keeps running after cancellation, its
  slot stays occupied until it exits. This does not cancel provider-side
  compute, charges or other work. Do not use this library to retry side effects.
- The event loop must stay responsive, and acceptance predicates must be short,
  deterministic, and side-effect free. The timeout is not process isolation.
  Capacity and cooldowns are per route name and process, not a distributed quota.
  Aliases for the same physical provider do not share limits; use one route for
  a shared quota, or enforce the shared quota at the provider gateway.
- The optional adapter accepts HTTPS or local loopback HTTP, disallows redirects,
  and requests uncompressed JSON. Use trusted endpoint configuration and
  egress controls. It is tested with an HTTP fixture, not a live provider.
  Multi-replica budgets, streaming recovery and semantic truth without an
  independent reference are out of scope.

Provider routers such as [LiteLLM](https://docs.litellm.ai/docs/router/learn/reliability)
already offer retries and fallback. This package is deliberately smaller: it
lets the application specify which output is acceptable and what to do when no
authorized route can produce it.

## Development

```sh
python -m pip install '.[http]'
python -m unittest discover -s tests -v
python -m examples.fault_drill
```

MIT licensed. No government, production, or customer deployment is implied.
