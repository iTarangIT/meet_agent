from meetingops_agent.analyzer import _mention_for
from meetingops_agent.models import Transcript
from meetingops_agent.analyzer import TranscriptAnalyzer


def test_mention_matches_first_name_key_for_full_owner_name():
    mapping = {"Aditya": "111", "Kartik": "222"}
    assert _mention_for("Aditya Tile", mapping) == "<@111>"
    assert _mention_for("aditya tile", mapping) == "<@111>"
    assert _mention_for("Kartik", mapping) == "<@222>"
    assert _mention_for("Unknown Person", mapping) is None


def test_analysis_from_parsed_keeps_constraint_and_validates_evidence():
    transcript = Transcript(
        id="m1", title="Sync", date=None, participants=["Aditya"],
        text="Aditya will build the API by Friday after the DB schema is finalized.",
    )
    analyzer = TranscriptAnalyzer(discord_user_mapping={"Aditya": "111"})
    parsed = {
        "meetingSummary": ["Discussed API build"],
        "decisions": [],
        "blockers": [],
        "actionItems": [
            {
                "owner": "Aditya",
                "discordMention": "<@111>",
                "task": "Build the API",
                "dueDate": "Friday",
                "constraint": "after the DB schema is finalized",
                "confidence": 0.95,
                "evidence": "Aditya will build the API by Friday after the DB schema is finalized.",
            }
        ],
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.constraint == "after the DB schema is finalized"
    assert item.dueDate == "Friday"
    assert item.discordMention == "<@111>"


def test_analysis_from_parsed_drops_item_with_unverifiable_evidence():
    transcript = Transcript(id="m1", title="Sync", date=None, participants=["Aditya"], text="Aditya will build the API.")
    analyzer = TranscriptAnalyzer()
    parsed = {"actionItems": [{"owner": "Aditya", "task": "Build the API", "dueDate": None, "confidence": 0.99, "evidence": "TOTALLY DIFFERENT SENTENCE NOT IN TRANSCRIPT"}]}
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert analysis.action_items == []
