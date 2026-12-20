import asyncio
import unittest
from unittest.mock import patch

from inference_guard import Call, Code, ProviderFailure, Route, Router


CONTRACT = frozenset({"invoice.v1"})
ALLOW = frozenset({"primary", "backup"})
GOOD = '{"amount_cents":840000}'


def accept(value):
    return value.keys() == {"amount_cents"} and type(value["amount_cents"]) is int and value["amount_cents"] == 840_000


def call(**kwargs):
    return Call(**({"prompt": "synthetic invoice", "contract": "invoice.v1", "allowed_routes": ALLOW,
                    "accept": accept, "deadline_s": 0.4} | kwargs))


def route(name, fn, timeout=0.08, capacity=1, contracts=CONTRACT):
    return Route(name, contracts, fn, timeout, capacity)


async def valid(prompt):
    return GOOD


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_stops_and_trace_omits_prompt(self):
        router = Router([route("primary", valid), route("backup", valid)])
        out = await router.run(call(prompt="PRIVATE_FIXTURE"))
        self.assertEqual((out.code, out.value), (Code.OK, {"amount_cents": 840_000}))
        self.assertEqual([a.route for a in out.attempts], ["primary"])
        self.assertNotIn("PRIVATE_FIXTURE", repr(out.attempts))

    async def test_wrong_value_is_rejected_and_fallback_rechecked(self):
        async def wrong(_):
            return '{"amount_cents":840001}'

        out = await Router([route("primary", wrong), route("backup", valid)]).run(call())
        self.assertEqual([x.code for x in out.attempts], [Code.INVALID, Code.OK])
        out = await Router([route("primary", wrong), route("backup", wrong)]).run(call())
        self.assertEqual((out.code, out.value), (Code.EXHAUSTED, None))

    async def test_ambiguous_json_and_unsafe_shapes(self):
        for raw in ([], "[]", "null", '{"amount_cents":840000,"amount_cents":840000}',
                    '{"amount_cents":840000,"x": NaN}', '{"amount_cents":840000,"x": 1e900}',
                    '{"amount_cents": true}', GOOD + " " * 200, '\ud800'):
            with self.subTest(raw=repr(raw)):
                async def malformed(_):
                    return raw

                out = await Router([route("primary", malformed)], max_output_bytes=64).run(call())
                self.assertEqual([a.code for a in out.attempts], [Code.INVALID])

    async def test_declared_contract_and_route_allowlist_both_required(self):
        seen = []
        async def record(prompt):
            seen.append(prompt)
            return GOOD

        router = Router([route("primary", record, contracts=frozenset({"other"})),
                         route("backup", record)])
        self.assertIsNone((await router.run(call(allowed_routes=frozenset({"primary"})))).value)
        self.assertEqual(seen, [])
        self.assertEqual((await router.run(call())).attempts[0].route, "backup")

    async def test_timeout_falls_back_only_with_remaining_budget(self):
        async def hangs(_):
            await asyncio.Event().wait()

        routes = [route("primary", hangs, 0.02), route("backup", valid)]
        out = await Router(routes).run(call())
        self.assertEqual([a.code for a in out.attempts], [Code.TIMEOUT, Code.OK])
        out = await Router(routes).run(call(deadline_s=0.005))
        self.assertEqual(out.code, Code.DEADLINE)
        self.assertEqual(len(out.attempts), 1)

    async def test_completion_time_not_observer_time_sets_attempt_deadline(self):
        original_wait = asyncio.wait

        async def delayed_observer(*args, **kwargs):
            result = await original_wait(*args, **kwargs)
            await asyncio.sleep(0.07)
            return result

        async def refused(_):
            raise ProviderFailure(Code.REFUSED)

        for provider, expected in [(valid, Code.OK), (refused, Code.REFUSED)]:
            with self.subTest(expected=expected):
                router = Router([route("primary", provider, 0.04), route("backup", valid)])
                with patch("inference_guard.core.asyncio.wait", side_effect=delayed_observer):
                    result = await router.run(call())
                self.assertEqual(result.code, expected)
                self.assertEqual([item.route for item in result.attempts], ["primary"])

    async def test_success_is_not_returned_after_overall_deadline(self):
        original_wait = asyncio.wait

        async def delayed_observer(*args, **kwargs):
            result = await original_wait(*args, **kwargs)
            await asyncio.sleep(0.06)
            return result

        router = Router([route("primary", valid)])
        with patch("inference_guard.core.asyncio.wait", side_effect=delayed_observer):
            result = await router.run(call(deadline_s=0.03))
        self.assertEqual((result.code, result.value), (Code.DEADLINE, None))

    async def test_429_cooldown_survives_initiator_cancellation(self):
        started, reported = asyncio.Event(), asyncio.Event()

        async def reports_after_cancel(_):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                reported.set()
                raise ProviderFailure(Code.RATE_LIMIT, retry_after=60) from None

        router = Router([route("primary", reports_after_cancel, 0.3),
                         route("backup", valid)])
        request = asyncio.create_task(router.run(call()))
        await asyncio.wait_for(started.wait(), 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(reported.wait(), 1)
        result = await router.run(call())
        self.assertEqual([a.code for a in result.attempts], [Code.COOLDOWN, Code.OK])

    async def test_attempt_count_does_not_reset_on_fallback(self):
        async def unavailable(_):
            raise ProviderFailure(Code.UNAVAILABLE)

        out = await Router([route("primary", unavailable), route("backup", valid)]).run(call(max_attempts=1))
        self.assertEqual(out.code, Code.EXHAUSTED)
        self.assertEqual(len(out.attempts), 1)

    async def test_refusal_access_and_unexpected_errors_stop(self):
        for failure, expected in [(ProviderFailure(Code.REFUSED), Code.REFUSED),
                                   (ProviderFailure(Code.DENIED), Code.DENIED),
                                   (RuntimeError("PRIVATE_FIXTURE"), Code.INTERNAL)]:
            async def broken(_):
                raise failure

            out = await Router([route("primary", broken), route("backup", valid)]).run(call())
            self.assertEqual((out.code, out.value, len(out.attempts)), (expected, None, 1))
            self.assertNotIn("PRIVATE_FIXTURE", repr(out))

    async def test_validator_exception_is_not_a_provider_failure(self):
        def broken(_):
            raise RuntimeError("fixture")

        out = await Router([route("primary", valid), route("backup", valid)]).run(call(accept=broken))
        self.assertEqual(out.code, Code.INTERNAL)
        self.assertEqual(len(out.attempts), 1)

    async def test_rate_limit_is_remembered_without_sleeping_the_request(self):
        times = 0
        async def throttled(_):
            nonlocal times
            times += 1
            raise ProviderFailure(Code.RATE_LIMIT, retry_after=60)

        router = Router([route("primary", throttled), route("backup", valid)])
        first = await router.run(call())
        second = await router.run(call())
        self.assertEqual([a.code for a in first.attempts], [Code.RATE_LIMIT, Code.OK])
        self.assertEqual([a.code for a in second.attempts], [Code.COOLDOWN, Code.OK])
        self.assertEqual(times, 1)

    async def test_timeout_does_not_free_capacity_while_adapter_keeps_running(self):
        release, cancelled, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()
        times = 0
        async def sticky(_):
            nonlocal times
            times += 1
            if times > 1:
                return GOOD
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                ended.set()
                return GOOD

        router = Router([route("primary", sticky, 0.02)])
        self.assertEqual((await router.run(call())).attempts[0].code, Code.TIMEOUT)
        await asyncio.wait_for(cancelled.wait(), 1)
        try:
            self.assertEqual((await router.run(call())).attempts[0].code, Code.BUSY)
            self.assertEqual(times, 1)
        finally:
            release.set()
        await asyncio.wait_for(ended.wait(), 1)
        self.assertEqual((await router.run(call())).code, Code.OK)

    async def test_burst_does_not_build_an_unbounded_queue(self):
        release, started = asyncio.Event(), asyncio.Event()
        calls = 0
        async def waits(_):
            nonlocal calls
            calls += 1
            if calls == 2:
                started.set()
            await release.wait()
            return GOOD

        router = Router([route("primary", waits, 1, capacity=2)])
        first = [asyncio.create_task(router.run(call(deadline_s=2))) for _ in range(2)]
        await asyncio.wait_for(started.wait(), 1)
        try:
            burst = await asyncio.gather(*(router.run(call()) for _ in range(100)))
            self.assertEqual(calls, 2)
            self.assertTrue(all(o.attempts[0].code is Code.BUSY for o in burst))
        finally:
            release.set()
            self.assertEqual([o.code for o in await asyncio.gather(*first)], [Code.OK] * 2)

    async def test_caller_cancellation_never_dispatches_fallback(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def hangs(_):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def forbidden(_):
            self.fail("fallback must not start on caller cancellation")

        router = Router([route("primary", hangs, 0.3), route("backup", forbidden)])
        request = asyncio.create_task(router.run(call()))
        await asyncio.wait_for(started.wait(), 1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(cancelled.wait(), 1)


if __name__ == "__main__":
    unittest.main()
