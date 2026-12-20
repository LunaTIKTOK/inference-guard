"""Run with python -m examples.fault_drill; no model calls or credentials."""
import asyncio
from collections import Counter

from inference_guard import Call, Code, ProviderFailure, Route, Router

GOOD = '{"amount_cents":840000}'
WRONG = '{"amount_cents":840001}'
CONTRACT = frozenset({"invoice.v1"})


def acceptable(value):
    return value.keys() == {"amount_cents"} and type(value["amount_cents"]) is int and value["amount_cents"] == 840_000


async def adapter(mode):
    if mode == "timeout":
        await asyncio.Event().wait()
    if mode == "rate":
        raise ProviderFailure(Code.RATE_LIMIT, retry_after=20)
    if mode == "refusal":
        raise ProviderFailure(Code.REFUSED)
    return {"valid": GOOD, "wrong": WRONG, "malformed": "{", "timeout": GOOD}[mode]


async def main():
    # Fixed, synthetic cases. One attempt baseline vs the same policy + allowed fallback.
    cases = [
        ("healthy", "valid", "valid", True),
        ("hang", "timeout", "valid", True),
        ("429", "rate", "valid", True),
        ("wrong value", "wrong", "valid", True),
        ("malformed", "malformed", "valid", True),
        ("both wrong", "wrong", "wrong", True),
        ("refusal", "refusal", "valid", True),
        ("no egress permission", "timeout", "valid", False),
    ]
    totals = Counter()
    print(f"{'scenario':22} {'one attempt':16} {'guard + fallback':20} attempts")
    for name, primary, backup, allowed in cases:
        def build():
            return Router([
                Route("primary", CONTRACT, lambda prompt: adapter(primary), 0.025),
                Route("backup", CONTRACT, lambda prompt: adapter(backup), 0.08),
            ])

        routes = frozenset({"primary", "backup"} if allowed else {"primary"})
        outcomes = [
            await build().run(Call("synthetic invoice", "invoice.v1", routes, acceptable, 0.2, budget))
            for budget in (1, 2)
        ]
        one, guarded = outcomes
        totals["one"] += one.code is Code.OK
        totals["guarded"] += guarded.code is Code.OK
        totals["invalid_accepts"] += sum(out.value is not None and not acceptable(out.value) for out in outcomes)
        codes = ", ".join(x.code.value for x in guarded.attempts if x.dispatched)
        print(f"{name:22} {one.code.value:16} {guarded.code.value:20} {codes}")

    print(f"Valid completions: {totals['one']}/{len(cases)} vs {totals['guarded']}/{len(cases)}")
    print(f"Invalid accepts: {totals['invalid_accepts']}")
    if (totals["one"], totals["guarded"], totals["invalid_accepts"]) != (1, 5, 0):
        raise SystemExit("unexpected fault drill result")


if __name__ == "__main__":
    asyncio.run(main())
