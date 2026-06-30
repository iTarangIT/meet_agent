from meetingops_agent.store import MeetingStore


def _meeting_rows(meeting_id="m1"):
    return [
        {
            "source": "meeting", "meeting_id": meeting_id, "ordinal": 0,
            "owner": "Aditya", "task": "Build the API", "due_label": "Friday",
            "due_date": "2026-06-26", "constraint_text": None,
            "discord_mention": "<@111>", "status": "pending", "created_at": "t0",
        },
        {
            "source": "meeting", "meeting_id": meeting_id, "ordinal": 1,
            "owner": "Kartik", "task": "Review logs", "due_label": "Not specified",
            "due_date": None, "constraint_text": "after deploy",
            "discord_mention": None, "status": "pending", "created_at": "t0",
        },
    ]


def test_sync_meeting_tasks_is_idempotent(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.sync_meeting_tasks(_meeting_rows())
    store.sync_meeting_tasks(_meeting_rows())  # re-sync same meeting
    assert len(store.all_tasks()) == 2


def test_resync_does_not_reset_done(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.sync_meeting_tasks(_meeting_rows())
    first_id = store.all_tasks()[0]["id"]
    assert store.set_task_status(first_id, "done") is True
    store.sync_meeting_tasks(_meeting_rows())  # re-sync must not revive it
    assert store.get_task(first_id)["status"] == "done"
    assert len(store.open_tasks()) == 1  # only the still-pending one


def test_add_manual_task_increments_and_persists(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    id1 = store.add_manual_task("Priya", "Call vendor", "Friday", "2026-06-26", "<@222>", "t1")
    id2 = store.add_manual_task("Priya", "Email client", "Not specified", None, "<@222>", "t1")
    assert id2 > id1
    assert len(store.all_tasks()) == 2  # NULL meeting_id/ordinal do not unique-collide


def test_crud_return_values(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    tid = store.add_manual_task("X", "do thing", None, None, None, "t1")
    assert store.set_task_status(tid, "done") is True
    assert store.set_task_status(9999, "done") is False
    assert store.update_task_due(tid, "Monday", "2026-06-22") is True
    assert store.update_task_due(9999, "Monday", "2026-06-22") is False
    assert store.remove_task(tid) is True
    assert store.remove_task(tid) is False
    assert store.get_task(tid) is None
