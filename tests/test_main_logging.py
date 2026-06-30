from meetingops_agent.config import Settings
from meetingops_agent.main import resolve_log_file


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def test_resolve_log_file_defaults_next_to_database():
    s = _settings(database_path="./data/meetingops.db", log_file=None)
    assert resolve_log_file(s).replace("\\", "/") == "data/meetingops.log"


def test_resolve_log_file_uses_explicit_log_file():
    s = _settings(log_file="/var/log/m.log")
    assert resolve_log_file(s) == "/var/log/m.log"
