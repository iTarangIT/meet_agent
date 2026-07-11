from meetingops_agent.formatters import (
    ALL_CLEAR,
    NO_NEW_MEETINGS,
    NO_TASKS,
    format_digest_messages,
    format_meeting_messages,
    format_open_tasks,
    meeting_choices,
)
from meetingops_agent.models import ActionItem, MeetingAnalysis, Task


def _item(owner, task, project=None, mention=None):
    return ActionItem(
        owner=owner, task=task, dueDate="Not specified", meetingId="m1",
        confidence=1.0, evidence="", discordMention=mention, project=project,
    )


def _analysis(items, title="Morning meet 7th", meeting_id="m1"):
    return MeetingAnalysis(
        meeting_id=meeting_id, title=title, date="2026-07-07 09:00 UTC",
        participants=["Aditya", "Rushikesh"], action_items=items,
    )


def _task(id, owner, task, project=None, due_label=None, mention=None):
    return Task(
        id=id, source="meeting", meeting_id="m1", ordinal=id, owner=owner, task=task,
        due_label=due_label, due_date=None, constraint=None, discord_mention=mention,
        status="pending", created_at=None, project=project,
    )


def test_meeting_messages_are_header_then_one_per_owner():
    messages = format_meeting_messages(
        _analysis([
            _item("Aditya", "Implement charging cycle analytics.", "IoT Dashboard", "<@111>"),
            _item("Aditya", "Restore the SSH tunnel.", "Infrastructure", "<@111>"),
            _item("Rushikesh", "Complete DPD validation.", "NBFC Dashboard"),
        ])
    )
    assert len(messages) == 3
    assert messages[0] == "📋 Tasks from: Morning meet 7th — 07/07/2026"
    assert messages[1] == (
        "👤 <@111>\n"
        "\n"
        "**IoT Dashboard**\n"
        "• Implement charging cycle analytics.\n"
        "\n"
        "**Infrastructure**\n"
        "• Restore the SSH tunnel."
    )
    assert messages[2].startswith("👤 Rushikesh")
    assert "**NBFC Dashboard**" in messages[2]


def test_meeting_messages_carry_no_due_dates_ids_or_confidence():
    messages = format_meeting_messages(
        _analysis([_item("Aditya", "Ship the dashboard.", "IoT Dashboard")])
    )
    body = "\n".join(messages)
    assert "[#" not in body
    assert "no deadline" not in body
    assert "by " not in body
    assert "Confidence" not in body


def test_unprojected_items_sit_directly_under_the_owner_and_come_first():
    messages = format_meeting_messages(
        _analysis([
            _item("Apoorv", "Review the IoT dashboard.", "IoT Dashboard"),
            _item("Apoorv", "Prioritize modules for the demo."),
        ])
    )
    owner_block = messages[1]
    assert owner_block.index("• Prioritize modules for the demo.") < owner_block.index("**IoT Dashboard**")


def test_meeting_with_no_items_says_so():
    messages = format_meeting_messages(_analysis([]))
    assert len(messages) == 1
    assert NO_TASKS in messages[0]


def test_long_owner_list_splits_at_a_project_boundary_within_the_limit():
    items = [_item("Aditya", f"Do task number {n} with some detail.", "IoT Dashboard") for n in range(40)]
    items += [_item("Aditya", f"Infra task number {n}.", "Infrastructure") for n in range(40)]
    messages = format_meeting_messages(_analysis(items), limit=1900)
    owner_messages = messages[1:]
    assert len(owner_messages) > 1
    assert all(len(m) <= 1900 for m in owner_messages)
    assert all(m.startswith("👤 Aditya") for m in owner_messages)
    assert "(cont.)" in owner_messages[1]
    # Nothing is lost in the split.
    body = "\n".join(owner_messages)
    assert body.count("• ") == 80


def test_digest_messages_cover_every_meeting_since_the_last_digest():
    messages = format_digest_messages([
        _analysis([_item("Aditya", "Fix the tunnel.", "Infrastructure")], title="Morning meet", meeting_id="m1"),
        _analysis([_item("Rushikesh", "Check DPD.", "NBFC Dashboard")], title="Evening review", meeting_id="m2"),
    ])
    body = "\n".join(messages)
    assert "📋 Tasks from: Morning meet" in body
    assert "📋 Tasks from: Evening review" in body


def test_digest_with_no_new_meetings():
    assert format_digest_messages([]) == [NO_NEW_MEETINGS]


def test_open_tasks_group_by_owner_then_project_and_keep_ids():
    text = format_open_tasks([
        _task(9, "Priya", "Call the vendor", project="Website", due_label="Friday"),
        _task(10, "Priya", "Email the client"),
    ])
    assert "👤 Priya" in text
    assert "**Website**" in text
    assert "• [#9] Call the vendor — by Friday" in text
    assert "• [#10] Email the client" in text


def test_open_tasks_empty():
    assert format_open_tasks([]) == ALL_CLEAR


def test_meeting_choices_carry_date_open_count_and_owners():
    analysis = _analysis([
        _item("Aditya", "Fix the tunnel.", "Infrastructure"),
        _item("Rushikesh", "Check DPD.", "NBFC Dashboard"),
    ])
    (label, description, meeting_id), = meeting_choices([analysis], {"m1": 2})
    assert label == "Morning meet 7th"
    assert description == "07/07/2026 · 2 open task(s) · 2 owner(s)"
    assert meeting_id == "m1"


def test_meeting_choices_respect_discord_option_length_caps():
    analysis = _analysis([_item("Aditya", "x")], title="T" * 200)
    (label, description, _), = meeting_choices([analysis])
    assert len(label) <= 100 and label.endswith("…")
    assert len(description) <= 100


def test_meeting_choices_fall_back_to_total_when_no_counts_given():
    analysis = _analysis([_item("Aditya", "x"), _item("Aditya", "y")])
    (_, description, _), = meeting_choices([analysis])
    assert "2 open task(s)" in description
