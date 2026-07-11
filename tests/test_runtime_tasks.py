from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.runtime import RuntimeStore
from meetingops_agent.store import MeetingStore


def _fixture(meeting_id="m1", meeting_date="2026-06-19 11:20 UTC"):
    transcript = Transcript(
        id=meeting_id, title="Sync", date=meeting_date,
        participants=["Aditya"], text="Aditya will build the API by Friday.",
    )
    analysis = MeetingAnalysis(
        meeting_id=meeting_id, title="Sync", date=meeting_date, participants=["Aditya"],
        summary=["Discussed the API"],
        action_items=[
            ActionItem("Aditya", "Build the API", "Friday", meeting_id, 0.95,
                       "Aditya will build the API by Friday.", "<@111>"),
        ],
    )
    return transcript, analysis


def test_storeless_tasks_get_ids_and_anchored_dates():
    rt = RuntimeStore()
    transcript, analysis = _fixture()
    rt.add(transcript, analysis)
    tasks = rt.open_tasks()
    assert len(tasks) == 1
    assert tasks[0].id == 1
    assert tasks[0].task == "Build the API"
    assert tasks[0].due_date == "2026-06-26"  # Friday anchored to next Friday after 06-19


def test_storeless_sync_is_idempotent():
    rt = RuntimeStore()
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis)
    rt.save_analysis(transcript, analysis)  # second poll, same meeting
    assert len(rt.open_tasks()) == 1


def test_hydrate_backfills_tasks_from_stored_meetings(tmp_path):
    db = str(tmp_path / "m.db")
    store = MeetingStore(db)
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.add(transcript, analysis)
    store.close()

    # Fresh process: the tasks table is repopulated from stored analyses on hydrate.
    store2 = MeetingStore(db)
    rt2 = RuntimeStore(store=store2)
    rt2.hydrate()
    assert len(rt2.open_tasks()) == 1
    assert rt2.open_tasks()[0].due_date == "2026-06-26"


def test_done_survives_resync(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis)
    task_id = rt.open_tasks()[0].id
    assert rt.complete_task(task_id) is True
    assert rt.open_tasks() == []
    # Re-saving the same meeting must not revive the completed task.
    rt.save_analysis(transcript, analysis)
    assert rt.open_tasks() == []


def test_recent_analyses_sort_by_meeting_date_not_processing_order(tmp_path):
    """A backfill processes every meeting at once, so created_at says nothing
    about recency — the picker must order by when the meeting actually happened."""
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    # Saved oldest-processed first, but deliberately out of date order.
    for meeting_id, meeting_date in (
        ("m1", "2026-07-04 09:00 UTC"),
        ("m2", "2026-07-06 09:00 UTC"),
        ("m3", "2026-07-05 09:00 UTC"),
        ("m4", None),  # undated -> sorts last
    ):
        transcript, analysis = _fixture(meeting_id, meeting_date)
        rt.save_analysis(transcript, analysis)

    assert [a.meeting_id for a in rt.recent_analyses(3)] == ["m2", "m3", "m1"]
    assert [a.meeting_id for a in rt.recent_analyses(5)][-1] == "m4"
    assert rt.get_analysis("m3").meeting_id == "m3"
    assert rt.get_analysis("nope") is None
    assert rt.open_task_counts()["m2"] == 1


def test_recent_analyses_work_without_a_store():
    rt = RuntimeStore()
    for meeting_id, meeting_date in (("m1", "2026-07-04 09:00 UTC"), ("m2", "2026-07-06 09:00 UTC")):
        transcript, analysis = _fixture(meeting_id, meeting_date)
        rt.save_analysis(transcript, analysis)
    assert [a.meeting_id for a in rt.recent_analyses(5)] == ["m2", "m1"]
    assert rt.open_task_counts() == {"m1": 1, "m2": 1}


def test_meetings_since_digest_starts_with_only_the_latest_meeting(tmp_path):
    """First run after deploy has no watermark: post the latest meeting, not the backlog."""
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    for meeting_id in ("m1", "m2", "m3"):
        transcript, analysis = _fixture(meeting_id)
        rt.save_analysis(transcript, analysis)

    assert [a.meeting_id for a in rt.meetings_since_digest()] == ["m3"]


def test_meetings_since_digest_returns_everything_after_the_watermark(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture("m1")
    rt.save_analysis(transcript, analysis)

    rt.mark_digest_posted()  # this morning's digest went out
    assert rt.meetings_since_digest() == []  # nothing new yet

    for meeting_id in ("m2", "m3"):  # a morning standup and an evening call
        transcript, analysis = _fixture(meeting_id)
        rt.save_analysis(transcript, analysis)

    assert [a.meeting_id for a in rt.meetings_since_digest()] == ["m2", "m3"]


def test_manual_task_lifecycle_storeless():
    rt = RuntimeStore()
    tid = rt.add_manual_task("Priya", "Call vendor", "Friday", "2026-06-26", "<@222>")
    assert rt.open_tasks()[0].id == tid
    assert rt.set_task_due(tid, "Monday", "2026-06-22") is True
    assert rt.open_tasks()[0].due_date == "2026-06-22"
    assert rt.complete_task(tid) is True
    assert rt.open_tasks() == []
    assert rt.remove_task(tid) is True
