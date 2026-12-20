"""Real loopback sockets, real adapter, synthetic provider responses."""
import asyncio
import json
import unittest

import httpx

from inference_guard import Call, Code, Route, Router
from inference_guard.http import ChatEndpoint


class LoopbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_hanging_primary_then_checked_http_fallback(self):
        paths = []
        release = asyncio.Event()
        connections = set()

        async def serve(reader, writer):
            job = asyncio.current_task()
            connections.add(job)
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.split(b"\r\n")
                path = lines[0].split()[1]
                size = next(int(line.split(b":", 1)[1]) for line in lines if line.lower().startswith(b"content-length:"))
                await reader.readexactly(size)
                paths.append(path)
                if path == b"/hang":
                    await release.wait()
                    return
                data = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": '{"value":35}'}}]}).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                             + f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
                await writer.drain()
            finally:
                connections.discard(job)
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        contract = frozenset({"proof.v1"})
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                endpoints = (ChatEndpoint(client, base + "/hang", "fixture"),
                             ChatEndpoint(client, base + "/ok", "fixture"))
                router = Router([Route("primary", contract, endpoints[0], 0.25),
                                 Route("backup", contract, endpoints[1], 1)])
                out = await router.run(Call("synthetic", "proof.v1", frozenset({"primary", "backup"}),
                                            lambda v: v == {"value": 35}, 2))
                self.assertEqual(paths, [b"/hang", b"/ok"])
                self.assertEqual([a.code for a in out.attempts], [Code.TIMEOUT, Code.OK])
                self.assertEqual(out.value, {"value": 35})
        finally:
            server.close()
            release.set()
            await asyncio.wait_for(asyncio.gather(*connections), 2)
            await server.wait_closed()
