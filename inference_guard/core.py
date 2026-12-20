"""Provider-neutral orchestration; one Router per asyncio event loop."""
from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Code(StrEnum):
    OK = "accepted"
    UNAVAILABLE = "unavailable"
    RATE_LIMIT = "rate_limit"
    TIMEOUT = "attempt_timeout"
    INVALID = "invalid_output"
    REFUSED = "refused"
    DENIED = "provider_denied"
    INTERNAL = "internal_error"
    BUSY = "at_capacity"
    COOLDOWN = "cooldown"
    DEADLINE = "deadline"
    EXHAUSTED = "exhausted"


_RETRYABLE = frozenset({Code.UNAVAILABLE, Code.RATE_LIMIT, Code.TIMEOUT, Code.INVALID})


class ProviderFailure(Exception):
    """Classified adapter failure; never put provider payloads in this exception."""

    def __init__(self, code: Code, *, retry_after: float = 0.0):
        if not isinstance(code, Code) or code not in {
            Code.UNAVAILABLE, Code.RATE_LIMIT, Code.INVALID, Code.REFUSED, Code.DENIED
        }:
            raise ValueError("invalid provider failure code")
        if not math.isfinite(retry_after) or retry_after < 0:
            raise ValueError("invalid cooldown")
        super().__init__(code.value)
        self.code = code
        self.retry_after = retry_after


def _positive(value: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


@dataclass(frozen=True, slots=True)
class Call:
    prompt: str
    contract: str
    allowed_routes: frozenset[str]
    accept: Callable[[dict[str, Any]], bool]
    deadline_s: float
    max_attempts: int = 2

    def __post_init__(self):
        if not _positive(self.deadline_s):
            raise ValueError("deadline_s must be finite and positive")
        if type(self.max_attempts) is not int or self.max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if not isinstance(self.allowed_routes, frozenset):
            raise TypeError("allowed_routes must be a frozenset")
        if not isinstance(self.prompt, str) or not self.contract or not callable(self.accept):
            raise ValueError("prompt, contract and acceptance predicate are required")


@dataclass(frozen=True, slots=True)
class Route:
    name: str
    contracts: frozenset[str]
    infer: Callable[[str], Awaitable[str]]
    timeout_s: float
    capacity: int = 1

    def __post_init__(self):
        if not self.name or not isinstance(self.contracts, frozenset) or not self.contracts:
            raise ValueError("route name and immutable contracts are required")
        if not _positive(self.timeout_s) or type(self.capacity) is not int or self.capacity < 1:
            raise ValueError("route timeout and capacity must be positive")
        if not callable(self.infer):
            raise ValueError("route requires an adapter")


@dataclass(frozen=True, slots=True)
class Attempt:
    route: str
    code: Code
    elapsed_ms: int
    dispatched: bool


@dataclass(frozen=True, slots=True)
class Outcome:
    code: Code
    value: dict[str, Any] | None
    attempts: tuple[Attempt, ...]


@dataclass(slots=True)
class _State:
    route: Route
    active: set[asyncio.Task] = field(default_factory=set)
    ready_at: float = 0.0


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _no_nonfinite(value):
    raise ValueError("non-finite number")


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite number")
    return parsed


def _parse_object(raw: str, limit: int):
    if not isinstance(raw, str) or len(raw) > limit:
        return None
    try:
        if len(raw.encode("utf-8")) > limit:
            return None
        value = json.loads(
            raw, object_pairs_hook=_no_duplicates, parse_constant=_no_nonfinite,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


class Router:
    """Serial fallback per request, with bounded concurrency across requests.

    Timed-out tasks retain their capacity slot until they actually exit.
    Providers and acceptance predicates must not block the event-loop thread.
    """

    def __init__(self, routes: Iterable[Route], *, max_output_bytes: int = 16_384):
        self._states = tuple(_State(route) for route in routes)
        if len({s.route.name for s in self._states}) != len(self._states):
            raise ValueError("route names must be unique")
        if type(max_output_bytes) is not int or max_output_bytes < 1:
            raise ValueError("max_output_bytes must be positive")
        self._max_output_bytes = max_output_bytes
        self._loop = None

    def _start(self, state: _State, prompt: str) -> asyncio.Task:
        clock = asyncio.get_running_loop().time

        async def invoke():
            try:
                raw = await state.route.infer(prompt)
            except ProviderFailure as failure:
                finished_at = clock()
                if failure.code is Code.RATE_LIMIT:
                    state.ready_at = max(state.ready_at, finished_at + failure.retry_after)
                return finished_at, failure.code, None
            except Exception:
                return clock(), Code.INTERNAL, None
            return clock(), Code.OK, raw

        task = asyncio.create_task(invoke())
        state.active.add(task)

        def release(done):
            state.active.discard(done)
            if not done.cancelled():
                done.exception()  # Consume late exceptions, never log payloads.

        task.add_done_callback(release)
        return task

    async def run(self, call: Call) -> Outcome:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        if self._loop is not loop:
            raise RuntimeError("create one Router per event loop")
        deadline = loop.time() + call.deadline_s
        attempts: list[Attempt] = []
        dispatched = 0

        def result(code: Code, value=None) -> Outcome:
            return Outcome(code, value, tuple(attempts))

        for state in self._states:
            route = state.route
            if route.name not in call.allowed_routes or call.contract not in route.contracts:
                continue
            start = loop.time()
            remaining = deadline - start
            attempt_deadline = min(deadline, start + route.timeout_s)
            if remaining <= 0:
                return result(Code.DEADLINE)
            if dispatched >= call.max_attempts:
                break
            if start < state.ready_at:
                attempts.append(Attempt(route.name, Code.COOLDOWN, 0, False))
                continue
            if sum(not task.done() for task in state.active) >= route.capacity:
                attempts.append(Attempt(route.name, Code.BUSY, 0, False))
                continue

            task = self._start(state, call.prompt)
            dispatched += 1
            value = None
            try:
                await asyncio.wait({task}, timeout=attempt_deadline - start)
            except asyncio.CancelledError:
                task.cancel()
                raise

            if not task.done():
                task.cancel()
                code = Code.TIMEOUT
            elif task.cancelled():
                code = Code.UNAVAILABLE  # The adapter self-cancelled.
            else:
                completed, code, raw = task.result()
                # A known terminal failure must never become a retryable timeout.
                if completed >= attempt_deadline and (code is Code.OK or code in _RETRYABLE):
                    code = Code.TIMEOUT
                if code is Code.OK and loop.time() < deadline:
                    value = _parse_object(raw, self._max_output_bytes)
                    try:
                        code = Code.OK if value is not None and call.accept(value) is True else Code.INVALID
                    except Exception:
                        code = Code.INTERNAL

            attempts.append(Attempt(route.name, code, int((loop.time() - start) * 1000), True))
            if loop.time() >= deadline:
                return result(Code.DEADLINE)
            if code is Code.OK:
                return result(Code.OK, value)
            if code not in _RETRYABLE:
                return result(code)

        return result(Code.DEADLINE if loop.time() >= deadline else Code.EXHAUSTED)
