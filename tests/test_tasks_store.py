import sqlite3

from meetingops_agent.store import MeetingStore


def _meeting_rows(meeting_id="m1"):
    return [
        {
            "source": "meeting", "meeting_id": meeting_id, "ordinal": 0,
            "owner": "Aditya", "task": "Build the API", "due_label": "Friday",
            "due_date": "2026-06-26", "constraint_text": None,
            "discord_mention": "<@111>", "status": "pending", "created_at": "t0",
            "project": "NBFC Dashboard",
        },
        {
            "source": "meeting", "meeting_id": meeting_id, "ordinal": 1,
            "owner": "Kartik", "task": "Review logs", "due_label": "Not specified",
            "due_date": None, "constraint_text": "after deploy",
            "discord_mention": None, "status": "pending", "created_at": "t0",
            "project": None,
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


def test_project_column_is_added_to_a_pre_existing_tasks_table(tmp_path):
    """The deployed DB already has a tasks table without `project`.

    CREATE TABLE IF NOT EXISTS cannot add the column, so opening the old DB must
    ALTER it — otherwise every task insert fails on the live box.
    """
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL "
        "DEFAULT 'meeting', meeting_id TEXT, ordinal INTEGER, owner TEXT NOT NULL, "
        "task TEXT NOT NULL, due_label TEXT, due_date TEXT, constraint_text TEXT, "
        "discord_mention TEXT, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT, "
        "UNIQUE(meeting_id, ordinal))"
    )
    conn.execute(
        "INSERT INTO tasks (owner, task, status) VALUES ('Aditya', 'Old task', 'pending')"
    )
    conn.commit()
    conn.close()

    store = MeetingStore(db)  # must migrate, not crash
    store.sync_meeting_tasks(_meeting_rows())
    tasks = store.all_tasks()
    assert tasks[0]["project"] is None  # the pre-existing row survives, unprojected
    assert tasks[0]["task"] == "Old task"
    assert any(t["project"] == "NBFC Dashboard" for t in tasks)


def test_meta_round_trip_and_default(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    assert store.get_meta("last_digest_at") is None
    store.set_meta("last_digest_at", "2026-07-07T09:30:00")
    assert store.get_meta("last_digest_at") == "2026-07-07T09:30:00"
    store.set_meta("last_digest_at", "2026-07-08T09:30:00")  # upsert
    assert store.get_meta("last_digest_at") == "2026-07-08T09:30:00"


def test_analyses_since_returns_only_newer_meetings(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.save_analysis("m1", {"meeting_id": "m1"}, "2026-07-06", "2026-07-06T10:00:00")
    store.save_analysis("m2", {"meeting_id": "m2"}, "2026-07-07", "2026-07-07T18:00:00")
    assert [a["meeting_id"] for a in store.analyses_since("2026-07-07T00:00:00")] == ["m2"]
    assert store.latest_analysis()["meeting_id"] == "m2"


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
