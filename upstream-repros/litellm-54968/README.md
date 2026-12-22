# LiteLLM #54968: duplicate alias fallback

Independent reproduction of [BerriAI/litellm#54968](https://github.com/BerriAI/litellm/issues/54968).

**Status:** reproduced on the published LiteLLM 1.114.2 wheel; configuration workaround verified. This is evidence for a pending upstream fix, not a patch applied to LiteLLM.

## Run

Use an isolated Python virtual environment with `litellm==1.114.2` installed. The test uses a loopback HTTP server, an invented API key, no paid inference, and exits with an assertion failure if the attempt sequence differs from the expected order.

```sh
python -B reproduce.py
```

Observed on Windows, December 22, 2026:

```text
response='ok'
attempts=['head', 'head', 'second']
counts={'head': 2, 'second': 1}
verdict=FAIL
```

The original route uses `model_group_alias={"my-router": "head"}` with `fallbacks=[{"my-router": ["head", "second"]}]` and no retries. The first synthetic endpoint always returns HTTP 503; the second returns a valid completion. The alias-resolved first model is tried twice.

Change only the fallback list to `fallbacks=[{"my-router": ["second"]}]` and rerun the same script. Observed:

```text
response='ok'
attempts=['head', 'second']
counts={'head': 1, 'second': 1}
verdict=PASS
```

The workaround removes the redundant first fallback explicitly; it does not change the library.

## Upstream investigation

At upstream commit `084b3ee2fdeef2cd2d3e3c21be970fc5067ac3fc`, Rust router-core's `run_fallbacks` records the failed requested spelling or pre-routing selection in `Tried::Target`; the alias destination can have a distinct identity. A straightforward fix that marks all alias lookup keys as already attempted is unsafe: lookup does not prove a provider call happened. It can skip a viable fallback after a selection failure or change deliberate parameterized attempts. A narrower candidate needs to bind the actual attempted deployment to its resolved group, maintain distinct order and parameterized targets, and test pre-routing, selection failures and streaming.

Native compilation and before/after regression testing are outstanding. The upstream source was reviewed; no upstream pull request or merge is claimed. The Python probe is limited to non-streaming SDK completions.
