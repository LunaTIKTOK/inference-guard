import os

import pytest

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from litellm.llms.openrouter.chat.transformation import OpenrouterConfig


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("effort", ["max", "high", "xhigh"])
def test_openrouter_reasoning_effort_passes_through(effort, stream):
    result = OpenrouterConfig().map_openai_params(
        non_default_params={"reasoning_effort": effort, "stream": stream},
        optional_params={},
        model="openrouter/deepseek/deepseek-r1",
        drop_params=False,
    )
    assert result["reasoning_effort"] == effort


@pytest.mark.parametrize("stream", [False, True])
def test_openrouter_max_preserves_caller_and_extras(stream):
    extras = {
        "transforms": ["middle-out"],
        "models": ["deepseek/deepseek-r1"],
        "route": "fallback",
    }
    params = {"reasoning_effort": "max", "stream": stream, **extras}
    expected = params.copy()

    result = OpenrouterConfig().map_openai_params(
        non_default_params=params,
        optional_params={},
        model="openrouter/deepseek/deepseek-r1",
        drop_params=False,
    )

    assert params == expected
    assert result["reasoning_effort"] == "max"
    assert result["extra_body"] == extras
