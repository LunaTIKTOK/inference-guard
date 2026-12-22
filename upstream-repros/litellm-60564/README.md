# LiteLLM / OpenRouter reasoning effort fidelity

[Upstream issue #60564](https://github.com/BerriAI/litellm/issues/60564) · [OpenRouter Chat API reference](https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion) · [Pinned upstream commit](https://github.com/BerriAI/litellm/commit/084b3ee2fdeef2cd2d3e3c21be970fc5067ac3fc)

OpenRouter lists `max` and `xhigh` separately. LiteLLM's Chat adapter rewrites explicit `max` to `xhigh`, which changes the request. This narrowly scoped patch preserves the requested value and the prior shallow-copy behavior for callers using `max`; it changes no other provider or reasoning setting.

## Evidence

Actual installed LiteLLM 1.114.2, Windows / Python 3.13, no model requests or credentials. The reproduction invokes the real local mapper in both stream modes, comparing its current class against the same release source with only the candidate replacement, in memory. Network connections are blocked. The installed library is untouched.

| Cases | Released baseline | Candidate |
| --- | ---: | ---: |
| max, max + extras, both stream flags | 0/4 | 4/4 |
| high / xhigh, both stream flags | 4/4 | 4/4 |
| Total | 4/8 | 8/8 |

The patch also updates the upstream regression expectations, and `git apply --check` passed against the pinned current source. Independent GPT-6.3 Astra review approved the scope. These are mapper tests, not a live-provider or streaming-transport test; the full current main suite was not built or run.

## Reproduce

In an isolated Python environment install LiteLLM 1.114.2 and pytest, then run:

```sh
python -B reproduce.py
```

The runner requires the exact released adapter blob, checks prior failing cases, runs the in-memory candidate, and leaves the installed package unchanged. It performs no network model calls. To inspect the changes on the pinned upstream checkout, run `git apply --check` with `reasoning-effort.patch`, then apply it and run the upstream targeted test file in the project's supported environment.

## Scope and attribution

The review is limited to explicit `max` mapping, control values and top-level caller dictionary preservation. The two stream flags exercise the same local parameter mapper; actual streaming behavior and nested mutable-list isolation were not independently tested. No upstream PR or merge is claimed. MIT upstream license included; candidate/test development used GPT-6.3 Astra and was independently executed and reviewed.
