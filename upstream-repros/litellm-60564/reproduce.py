"""Reproduce #60564 on released LiteLLM 1.114.2 without network access."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import runpy
import socket
import sys
import types

for key in list(os.environ):
    if any(part in key.upper() for part in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
        os.environ.pop(key, None)
os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", LITELLM_TELEMETRY="False", OTEL_SDK_DISABLED="true")


def deny(*_args, **_kwargs):
    raise RuntimeError("Network blocked in local mapper test")


socket.socket.connect = deny
socket.socket.connect_ex = deny

import litellm.llms.openrouter.chat.transformation as module

root = Path(__file__).resolve().parent
version = importlib.metadata.version("litellm")
assert version == "1.114.2", version
raw = Path(module.__file__).read_bytes().replace(b"\r\n", b"\n")
assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == "a58771ccf455e3644b72c9457c12310ac07db458"
source = raw.decode("utf-8")
for change in json.loads((root / "source-replacements.json").read_text(encoding="utf-8")):
    assert source.count(change["old"]) == 1
    source = source.replace(change["old"], change["new"], 1)

candidate = types.ModuleType("litellm.llms.openrouter.chat._local_effort_candidate")
candidate.__file__ = module.__file__
candidate.__package__ = module.__package__
sys.modules[candidate.__name__] = candidate
exec(compile(source, module.__file__, "exec"), candidate.__dict__)


def run(name, cls):
    module.OpenrouterConfig = cls
    tests = runpy.run_path(str(root / "test_openrouter_effort.py"))
    cases = []
    for stream in (False, True):
        for effort in ("max", "high", "xhigh"):
            try:
                tests["test_openrouter_reasoning_effort_passes_through"](effort, stream)
                cases.append([effort, stream, "PASS"])
            except AssertionError:
                cases.append([effort, stream, "FAIL"])
        try:
            tests["test_openrouter_max_preserves_caller_and_extras"](stream)
            cases.append(["max+extras", stream, "PASS"])
        except AssertionError:
            cases.append(["max+extras", stream, "FAIL"])
    print(name, json.dumps(cases), flush=True)
    return sum(case[2] == "PASS" for case in cases)


original = module.OpenrouterConfig
try:
    print("release", version, flush=True)
    baseline = run("baseline", original)
    fixed = run("candidate", candidate.OpenrouterConfig)
    assert (baseline, fixed) == (4, 8), (baseline, fixed)
finally:
    module.OpenrouterConfig = original
