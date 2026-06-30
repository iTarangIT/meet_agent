from meetingops_agent.config import Settings
from meetingops_agent.discord_bot import should_post_digest


def _settings(**over):
    base = dict(discord_bot_token="t", fireflies_api_key="k")
    base.update(over)
    return Settings(**base)


def test_should_post_digest_skips_sunday_by_default():
    mon_to_sat = frozenset({0, 1, 2, 3, 4, 5})
    assert should_post_digest(6, mon_to_sat) is False  # Sunday
    assert should_post_digest(0, mon_to_sat) is True   # Monday
    assert should_post_digest(5, mon_to_sat) is True   # Saturday


def test_digest_defaults():
    s = _settings()
    assert s.daily_digest_enabled is True
    assert s.daily_digest_time == "09:30"
    assert s.daily_digest_tz == "Asia/Kolkata"
    assert s.daily_digest_days == frozenset({0, 1, 2, 3, 4, 5})


def test_digest_time_obj_is_tz_aware():
    t = _settings().digest_time_obj()
    assert (t.hour, t.minute) == (9, 30)
    assert t.tzinfo is not None
