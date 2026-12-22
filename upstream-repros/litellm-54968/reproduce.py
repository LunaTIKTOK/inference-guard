import os
import sys

for name in tuple(os.environ):
    upper = name.upper()
    if upper.endswith(("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_CREDENTIALS")) or upper.startswith(
        ("OPENAI_", "AZURE_", "AWS_", "GOOGLE_", "ANTHROPIC_", "LITELLM_")
    ):
        os.environ.pop(name, None)

for name in tuple(os.environ):
    if name.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}:
        os.environ.pop(name, None)

os.environ.update(
    LITELLM_LOCAL_MODEL_COST_MAP="True",
    LITELLM_TELEMETRY="False",
    DO_NOT_TRACK="1",
    NO_PROXY="127.0.0.1,localhost,::1",
)

import asyncio
import json
import socket
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version


def restrict_network(event, args):
    if event == "socket.getaddrinfo":
        if args[0] not in ("127.0.0.1", "::1", "localhost", None):
            raise PermissionError(f"Non-loopback DNS lookup blocked: {args[0]!r}")
    elif event in ("socket.connect", "socket.sendto"):
        sock, address = args
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if address[0] not in ("127.0.0.1", "::1"):
                raise PermissionError(f"Non-loopback connection blocked: {address!r}")


sys.addaudithook(restrict_network)

import litellm
from litellm import Router

litellm.telemetry = False


async def test_router_alias_fallback():
    attempts = []
    counts = Counter()
    lock = threading.Lock()
    response_text = None
    passed = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send_json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            model = payload.get("model")

            with lock:
                attempts.append(model)
                counts[model] += 1

            if self.path != "/v1/chat/completions":
                self.send_json(404, {"error": {"message": "Unexpected path"}})
                return

            if self.headers.get("Authorization") != "Bearer test-only":
                self.send_json(401, {"error": {"message": "Unexpected API key"}})
                return

            if model == "head":
                self.send_json(
                    503,
                    {
                        "error": {
                            "message": "Synthetic head failure",
                            "type": "server_error",
                            "param": None,
                            "code": "service_unavailable",
                        }
                    },
                )
                return

            if model == "second":
                self.send_json(
                    200,
                    {
                        "id": "chatcmpl-synthetic",
                        "object": "chat.completion",
                        "created": 1700000000,
                        "model": "second",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "ok",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 1,
                            "completion_tokens": 1,
                            "total_tokens": 2,
                        },
                    },
                )
                return

            self.send_json(400, {"error": {"message": f"Unexpected model: {model!r}"}})

    installed = version("litellm")
    if installed != "1.114.2":
        raise RuntimeError(f"Expected LiteLLM 1.114.2, found {installed}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()

    try:
        api_base = f"http://127.0.0.1:{server.server_port}/v1"

        router = Router(
            model_list=[
                {
                    "model_name": group,
                    "litellm_params": {
                        "model": f"openai/{group}",
                        "api_base": api_base,
                        "api_key": "test-only",
                        "timeout": 5.0,
                        "max_retries": 0,
                        "num_retries": 0,
                    },
                }
                for group in ("head", "second")
            ],
            model_group_alias={"my-router": "head"},
            fallbacks=[{"my-router": ["head", "second"]}],
            num_retries=0,
            timeout=5.0,
        )

        async with asyncio.timeout(20.0):
            response = await router.acompletion(
                model="my-router",
                messages=[{"role": "user", "content": "Reply with ok"}],
                timeout=5.0,
                num_retries=0,
                max_retries=0,
            )

        response_text = response.choices[0].message.content

        with lock:
            actual = attempts.copy()
            actual_counts = counts.copy()

        expected = ["head", "second"]
        if actual != expected:
            raise AssertionError(f"Expected attempts {expected!r}, got {actual!r}")

        if actual_counts != Counter({"head": 1, "second": 1}):
            raise AssertionError(f"Unexpected request counts: {dict(actual_counts)!r}")

        if response_text != "ok":
            raise AssertionError(f"Expected response 'ok', got {response_text!r}")

        passed = True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)

        with lock:
            print(f"response={response_text!r}")
            print(f"attempts={attempts!r}")
            print(f"counts={dict(counts)!r}")
            print(f"verdict={'PASS' if passed else 'FAIL'}", flush=True)


if __name__ == "__main__":
    asyncio.run(test_router_alias_fallback())
