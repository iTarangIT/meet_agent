import os

from meetingops_agent.config import Settings


def test_from_env_defaults_for_new_settings(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    for var in ("DATABASE_PATH", "LOG_LEVEL", "LOG_FILE", "FIREFLIES_MAX_RETRIES", "FIREFLIES_RETRY_BASE_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    s = Settings.from_env(env_file=None)
    assert s.database_path == "./data/meetingops.db"
    assert s.log_level == "INFO"
    assert s.log_file is None
    assert s.fireflies_max_retries == 3
    assert s.fireflies_retry_base_seconds == 2.0


def test_from_env_reads_new_settings(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    monkeypatch.setenv("DATABASE_PATH", "/data/x.db")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FILE", "/var/log/m.log")
    monkeypatch.setenv("FIREFLIES_MAX_RETRIES", "5")
    monkeypatch.setenv("FIREFLIES_RETRY_BASE_SECONDS", "1.5")
    s = Settings.from_env(env_file=None)
    assert s.database_path == "/data/x.db"
    assert s.log_level == "DEBUG"
    assert s.log_file == "/var/log/m.log"
    assert s.fireflies_max_retries == 5
    assert s.fireflies_retry_base_seconds == 1.5


def test_poll_seconds_zero_is_preserved_for_manual_mode(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "t")
    monkeypatch.setenv("FIREFLIES_API_KEY", "k")
    monkeypatch.setenv("FIREFLIES_POLL_SECONDS", "0")
    s = Settings.from_env(env_file=None)
    assert s.fireflies_poll_seconds == 0
