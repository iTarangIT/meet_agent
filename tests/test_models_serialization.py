from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript


def test_action_item_has_optional_constraint_defaulting_none():
    item = ActionItem(owner="Aditya", task="Build the API", dueDate="Friday", meetingId="m1")
    assert item.constraint is None


def test_transcript_round_trips_through_dict():
    t = Transcript(
        id="m1", title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya", "Kartik"], text="Aditya will build the API.",
        link="https://x/t/m1", status="completed", fireflies_summary={"overview": "x"},
    )
    assert Transcript.from_dict(t.to_dict()) == t


def test_action_item_round_trips_through_dict_including_constraint():
    item = ActionItem(
        owner="Aditya", task="Build the API", dueDate="Friday", meetingId="m1",
        confidence=0.95, evidence="Aditya will build the API by Friday.",
        discordMention="<@111>", status="pending", constraint="after DB schema is finalized",
    )
    assert ActionItem.from_dict(item.to_dict()) == item


def test_meeting_analysis_round_trips_with_nested_action_items():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya"], summary=["Discussed API"], decisions=["Ship it"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", "m1", 0.95, "Aditya will build the API by Friday.", "<@111>", "pending", "after DB schema")],
        blockers=["CRM creds missing"], flags=["Unmapped participant: Bob"],
        topics=["Api"], transcript_link="https://x", transcript_excerpt="excerpt",
    )
    restored = MeetingAnalysis.from_dict(analysis.to_dict())
    assert restored == analysis


def test_structured_json_includes_constraint_key():
    analysis = MeetingAnalysis(
        meeting_id="m1", title="Sync", date=None, participants=[],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", "m1", 0.95, "Aditya will build the API by Friday.", "<@111>", "pending", "after DB schema")],
    )
    assert analysis.to_structured_json()["actionItems"][0]["constraint"] == "after DB schema"
