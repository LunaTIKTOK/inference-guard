"""Compare router outcomes against one synthetic loopback fixture; not a benchmark."""
import asyncio
import json
from pathlib import Path
import sys

import httpx

from inference_guard import Call, Code, Route, Router
from inference_guard.http import ChatEndpoint

CASES = {
    "/ok": ["accepted"],
    "/wrong": ["invalid", "accepted"],
    "/hang": ["timeout", "accepted"],
    "/unavailable": ["unavailable", "accepted"],
    "/rate": ["rate_limit", "accepted"],
    "/refused": ["refused"],
    "/denied": ["denied"],
}
PAYLOADS = {
    "/wrong": '{"value":36}',
    "/float": '{"value":35.0}',
    "/exponent": '{"value":3.5e1}',
    "/big-int": '{"value":18446744073709551617}',
    "/bool": '{"value":true}',
    "/string": '{"value":"35"}',
    "/duplicate": r'{"value":36,"val\u0075e":35}',
    "/escaped-key": r'{"val\u0075e":35}',
    "/array": '[{"value":35}]',
    "/extra-key": '{"value":35,"note":null}',
    "/at-byte-limit": r'{"value":35}'.ljust(64),
    "/over-byte-limit": r'{"value":35}'.ljust(65),
}
CASES.update({
    path: ["accepted"] if path in {"/escaped-key", "/at-byte-limit"} else ["invalid", "accepted"]
    for path in PAYLOADS
})
CODES = {Code.TIMEOUT: "timeout", Code.INVALID: "invalid", Code.DENIED: "denied"}


async def run_case(executable, first):
    paths = []
    active = set()
    unwedge = asyncio.Event()

    async def serve(reader, writer):
        task = asyncio.current_task()
        active.add(task)
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            request, *header_lines = headers.split("\r\n")
            _, path, _ = request.split()
            size = next(int(line.split(":", 1)[1]) for line in header_lines
                        if line.lower().startswith("content-length:"))
            request_body = json.loads(await reader.readexactly(size))
            assert request_body["model"] == "fixture"
            paths.append(path)
            if path == "/hang":
                await unwedge.wait()
                return
            status = {"/rate": "429 Too Many Requests", "/unavailable": "503 Unavailable",
                      "/denied": "403 Forbidden"}.get(path, "200 OK")
            data = json.dumps({
                "choices": [{
                    "message": {"content": PAYLOADS.get(path, '{"value":35}')},
                    "finish_reason": "content_filter" if path == "/refused" else "stop",
                }],
            }).encode()
            writer.write(f"HTTP/1.1 {status}\r\nConnection: close\r\n"
                         f"Content-Length: {len(data)}\r\nRetry-After: 1\r\n\r\n".encode() + data)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            finally:
                active.discard(task)

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    contract = frozenset({"proof.v1"})
    allowed = frozenset({"primary", "backup"})
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            base = f"http://127.0.0.1:{port}"
            router = Router([Route(name, contract, ChatEndpoint(client, base + path, "fixture", max_response_bytes=4096), .25)
                             for name, path in (("primary", first), ("backup", "/ok"))],
                            max_output_bytes=64)
            outcome = await router.run(Call("synthetic", "proof.v1", allowed,
                                            lambda obj: type(obj.get("value")) is int
                                            and obj == {"value": 35}, 2, 2))
        python_result = {"code": CODES.get(outcome.code, outcome.code.value),
                         "attempts": [CODES.get(a.code, a.code.value) for a in outcome.attempts],
                         "value": outcome.value}
        python_paths, paths[:] = list(paths), []
        native = await asyncio.create_subprocess_exec(
            str(executable), str(port), first, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(native.communicate(), 5)
        finally:
            if native.returncode is None:
                native.kill()
                await native.wait()
        assert native.returncode == 0, stderr
        native_result = json.loads(stdout)
        expected = CASES[first]
        assert native_result == python_result, (first, native_result, python_result)
        assert native_result["attempts"] == expected, (first, native_result, expected)
        assert python_paths == paths == ([first, "/ok"] if len(expected) == 2 else [first]), paths
        print(f"{first}: {' → '.join(expected)}")
    finally:
        server.close()
        unwedge.set()
        await server.wait_closed()
        await asyncio.gather(*list(active))


async def main(executable):
    for first in CASES:
        await run_case(executable, first)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
