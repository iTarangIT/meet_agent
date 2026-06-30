from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.store import MeetingStore


def _analysis(meeting_id="m1"):
    return MeetingAnalysis(
        meeting_id=meeting_id, title="Sync", date="2026-06-29 10:00 UTC",
        participants=["Aditya"], summary=["Discussed API"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", meeting_id, 0.95, "Aditya will build the API by Friday.", "<@111>")],
    )


def test_save_and_reload_analysis_and_transcript(tmp_path):
    db = str(tmp_path / "m.db")
    store = MeetingStore(db)
    analysis = _analysis()
    transcript = Transcript(id="m1", title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API by Friday.")
    store.upsert_meeting("m1", "Sync", "2026-06-29T10:00:00", posted=True)
    store.save_analysis("m1", analysis.to_dict(), analysis.date, "2026-06-29T10:00:00")
    store.save_transcript("m1", transcript.to_dict())
    store.close()

    reopened = MeetingStore(db)
    assert reopened.processed_ids() == {"m1"}
    payloads = reopened.all_analyses()
    assert len(payloads) == 1
    assert MeetingAnalysis.from_dict(payloads[0]) == analysis
    transcripts = reopened.all_transcripts()
    assert Transcript.from_dict(transcripts["m1"]) == transcript


def test_posted_lifecycle(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.upsert_meeting("m1", "Sync", "t", posted=False)
    store.save_analysis("m1", _analysis().to_dict(), None, "t")
    assert store.unposted_ids() == {"m1"}
    store.mark_posted("m1")
    assert store.unposted_ids() == set()
    assert store.processed_ids() == {"m1"}


def test_upsert_meeting_is_idempotent(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    store.upsert_meeting("m1", "Sync", "t", posted=False)
    store.upsert_meeting("m1", "Sync renamed", "t2", posted=True)
    assert store.processed_ids() == {"m1"}
    assert store.unposted_ids() == set()
