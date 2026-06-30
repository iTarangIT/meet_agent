from meetingops_agent.models import ActionItem, MeetingAnalysis, Transcript
from meetingops_agent.runtime import RuntimeStore
from meetingops_agent.store import MeetingStore


def _fixture(meeting_id="m1"):
    transcript = Transcript(id=meeting_id, title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API by Friday.")
    analysis = MeetingAnalysis(
        meeting_id=meeting_id, title="Sync", date=None, participants=["Aditya"],
        summary=["Discussed dealer onboarding and API integration"],
        action_items=[ActionItem("Aditya", "Build the API", "Friday", meeting_id, 0.95, "Aditya will build the API by Friday.", "<@111>")],
    )
    return transcript, analysis


def test_add_writes_through_and_hydrate_restores(tmp_path):
    db = str(tmp_path / "m.db")
    store = MeetingStore(db)
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.add(transcript, analysis)
    store.close()

    store2 = MeetingStore(db)
    rt2 = RuntimeStore(store=store2)
    rt2.hydrate()
    assert rt2.latest == analysis
    assert rt2.pending_tasks("aditya")[0].task == "Build the API"
    assert rt2.search("integration") == [analysis]
    assert "m1" in rt2.processed_meeting_ids


def test_save_analysis_unposted_then_mark_posted(tmp_path):
    store = MeetingStore(str(tmp_path / "m.db"))
    rt = RuntimeStore(store=store)
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis, posted=False)
    assert rt.unposted_analyses() == [analysis]
    rt.mark_posted("m1")
    assert rt.unposted_analyses() == []


def test_runtime_store_works_without_persistence():
    rt = RuntimeStore()  # store is None
    transcript, analysis = _fixture()
    rt.save_analysis(transcript, analysis, posted=False)
    assert rt.latest == analysis
    assert rt.unposted_analyses() == []  # no store => nothing tracked as unposted
    rt.mark_posted("m1")  # no-op, must not raise
