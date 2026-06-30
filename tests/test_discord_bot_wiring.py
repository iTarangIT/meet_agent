from meetingops_agent.config import Settings
from meetingops_agent.discord_bot import llm_status_line


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def test_llm_status_line_active_when_key_present():
    line = llm_status_line(_settings(openai_api_key="sk-x", openai_model="gpt-4o-mini"))
    assert "ACTIVE" in line
    assert "gpt-4o-mini" in line


def test_llm_status_line_degraded_when_key_missing():
    line = llm_status_line(_settings(openai_api_key=None))
    assert "DEGRADED" in line
    assert "OPENAI_API_KEY" in line
