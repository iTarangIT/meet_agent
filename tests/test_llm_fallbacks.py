import pytest

from meetingops_agent.analyzer import TranscriptAnalyzer, _parse_json_content
from meetingops_agent.config import Settings
from meetingops_agent.discord_bot import llm_status_line
from meetingops_agent.models import LLMProvider


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def _providers():
    return [
        LLMProvider("openai", "https://api.openai.com/v1", "sk-x", "gpt-4o"),
        LLMProvider("deepseek", "https://nv/v1", "nv-x", "deepseek-ai/deepseek-v3_1", json_mode=False, disable_thinking=True),
        LLMProvider("glm", "https://nv/v1", "nv-x", "zai-org/glm-4.5", json_mode=False),
    ]


class Chain:
    """Fails the first `fail` providers, then answers."""

    def __init__(self, fail: int):
        self.fail = fail
        self.tried: list[str] = []

    async def __call__(self, provider, system, user):
        self.tried.append(provider.name)
        if len(self.tried) <= self.fail:
            raise RuntimeError("HTTP 429: rate limited")
        return {"actionItems": [{"owner": "Aditya", "task": "Ship it"}]}


# --- config -------------------------------------------------------------------

def test_no_keys_means_no_providers():
    assert _settings().llm_providers() == []


def test_fallbacks_are_ignored_without_a_fallback_key():
    settings = _settings(openai_api_key="sk-x", fallback_models=("deepseek-ai/deepseek-v3_1",))
    assert [p.name for p in settings.llm_providers()] == ["openai"]


def test_provider_chain_is_primary_then_fallbacks_in_order():
    settings = _settings(
        openai_api_key="sk-x",
        fallback_api_key="nvapi-x",
        fallback_models=("deepseek-ai/deepseek-v3_1", "zai-org/glm-4.5"),
    )
    providers = settings.llm_providers()
    assert [p.model for p in providers] == ["gpt-4o", "deepseek-ai/deepseek-v3_1", "zai-org/glm-4.5"]
    assert providers[0].json_mode is True and providers[0].disable_thinking is False
    # DeepSeek's reasoning mode must be switched off or it returns thoughts, not JSON.
    assert providers[1].disable_thinking is True
    assert providers[1].extra_body() == {"chat_template_kwargs": {"thinking": False}}
    # The gateway may not honour response_format, so fallbacks are parsed leniently.
    assert providers[1].json_mode is False
    assert providers[2].disable_thinking is False and providers[2].extra_body() == {}


def test_fallbacks_work_without_a_primary_key():
    settings = _settings(fallback_api_key="nvapi-x", fallback_models=("zai-org/glm-4.5",))
    assert [p.name for p in settings.llm_providers()] == ["glm-4.5"]


# --- the chain ----------------------------------------------------------------

async def test_first_healthy_provider_wins_and_later_ones_are_not_called():
    analyzer = TranscriptAnalyzer(session=object(), providers=_providers())
    chain = Chain(fail=0)
    analyzer._call_provider = chain
    assert await analyzer._chat_json("sys", "user") == {"actionItems": [{"owner": "Aditya", "task": "Ship it"}]}
    assert chain.tried == ["openai"]


async def test_primary_failure_falls_through_to_deepseek():
    analyzer = TranscriptAnalyzer(session=object(), providers=_providers())
    chain = Chain(fail=1)
    analyzer._call_provider = chain
    result = await analyzer._chat_json("sys", "user")
    assert chain.tried == ["openai", "deepseek"]
    assert result["actionItems"]


async def test_all_providers_failing_raises_with_every_reason():
    analyzer = TranscriptAnalyzer(session=object(), providers=_providers())
    analyzer._call_provider = Chain(fail=3)
    with pytest.raises(RuntimeError) as exc:
        await analyzer._chat_json("sys", "user")
    message = str(exc.value)
    assert "all LLM providers failed" in message
    for name in ("openai", "deepseek", "glm"):
        assert name in message


async def test_analyze_degrades_to_heuristics_when_every_provider_dies():
    from meetingops_agent.models import Transcript

    async def dead(provider, system, user):
        raise RuntimeError("HTTP 500")

    analyzer = TranscriptAnalyzer(session=object(), providers=_providers())
    analyzer._call_provider = dead
    transcript = Transcript(
        id="m1", title="Sync", date=None, participants=["Aditya"],
        text="Aditya will build the API by Friday.",
    )
    analysis = await analyzer.analyze(transcript)  # must not raise
    assert [(i.owner, i.task) for i in analysis.action_items] == [("Aditya", "Build the API")]


# --- lenient JSON parsing (fallbacks get no json_mode) -------------------------

def test_parse_json_content_handles_fences_and_preamble():
    assert _parse_json_content('{"a": 1}') == {"a": 1}
    assert _parse_json_content('```json\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_content('Here is the JSON:\n{"a": 1}\nHope that helps!') == {"a": 1}


def test_parse_json_content_rejects_non_objects():
    with pytest.raises(ValueError):
        _parse_json_content("no json here at all")
    with pytest.raises(ValueError):
        _parse_json_content("[1, 2, 3]")


# --- startup log ---------------------------------------------------------------

def test_status_line_names_the_fallback_chain():
    line = llm_status_line(
        _settings(openai_api_key="sk-x", fallback_api_key="nvapi-x",
                  fallback_models=("deepseek-ai/deepseek-v3_1", "zai-org/glm-4.5"))
    )
    assert "ACTIVE (model=gpt-4o" in line
    assert "fallbacks: deepseek-ai/deepseek-v3_1 -> zai-org/glm-4.5" in line
    assert "sk-x" not in line and "nvapi-x" not in line  # never log a key


def test_status_line_degrades_without_any_key():
    assert "DEGRADED" in llm_status_line(_settings())
