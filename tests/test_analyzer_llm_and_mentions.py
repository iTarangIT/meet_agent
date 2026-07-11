from meetingops_agent.analyzer import TranscriptAnalyzer, _mention_for
from meetingops_agent.models import Transcript


def test_mention_matches_first_name_key_for_full_owner_name():
    mapping = {"Aditya": "111", "Kartik": "222"}
    assert _mention_for("Aditya Tile", mapping) == "<@111>"
    assert _mention_for("aditya tile", mapping) == "<@111>"
    assert _mention_for("Kartik", mapping) == "<@222>"
    assert _mention_for("Unknown Person", mapping) is None


def test_analysis_from_parsed_keeps_project_and_constraint():
    transcript = Transcript(
        id="m1", title="Sync", date=None, participants=["Aditya"],
        text="Aditya will build the API by Friday after the DB schema is finalized.",
    )
    analyzer = TranscriptAnalyzer(discord_user_mapping={"Aditya": "111"})
    parsed = {
        "meetingSummary": ["Discussed API build"],
        "actionItems": [
            {
                "owner": "Aditya",
                "discordMention": "<@111>",
                "project": "NBFC Dashboard",
                "task": "Build the API",
                "constraint": "after the DB schema is finalized",
            }
        ],
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.task == "Build the API."  # normalized to a sentence
    assert item.project == "NBFC Dashboard"
    assert item.constraint == "after the DB schema is finalized"
    assert item.discordMention == "<@111>"


def test_llm_items_are_kept_without_verbatim_evidence():
    """The LLM is allowed to interpret: an inferred task with no quote survives.

    This is the inverse of the old rule, and is what lets a rambling Hinglish
    standup produce a complete work-list instead of one lucky exact-match item.
    """
    transcript = Transcript(
        id="m1", title="Standup", date=None, participants=["Aditya"],
        text="Apoorv Gupta (00:30): Charging cycles go consider Karo with 50 SoC increase.",
    )
    analyzer = TranscriptAnalyzer()
    parsed = {
        "actionItems": [
            {
                "owner": "Aditya",
                "project": "IoT Dashboard",
                "task": "Consider only charging cycles with an SOC increase of at least 50%",
            }
        ]
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert len(analysis.action_items) == 1
    assert analysis.action_items[0].project == "IoT Dashboard"


def test_speculative_wording_no_longer_drops_the_item():
    transcript = Transcript(
        id="m1", title="Standup", date=None, participants=["Rushikesh"],
        text="Apoorv: So maybe you can put an LLM, but there are other libraries also.",
    )
    analyzer = TranscriptAnalyzer()
    parsed = {
        "actionItems": [
            {"owner": "Rushikesh", "project": "NBFC Dashboard", "task": "Research suitable validation libraries"}
        ]
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert [i.task for i in analysis.action_items] == ["Research suitable validation libraries."]


def test_owner_is_canonicalized_against_participants_and_duplicates_dropped():
    transcript = Transcript(
        id="m1", title="Sync", date=None, participants=["Rushikesh Kasav"], text="...",
    )
    analyzer = TranscriptAnalyzer()
    parsed = {
        "actionItems": [
            {"owner": "Rushikesh", "task": "Complete DPD validation"},
            {"owner": "rushikesh", "task": "Complete DPD validation"},  # duplicate
            {"owner": "", "task": "Orphan task"},  # no owner -> dropped
            {"owner": "Rushikesh", "task": "it"},  # vacuous -> dropped
        ]
    }
    analysis = analyzer._analysis_from_parsed(transcript, parsed)
    assert [(i.owner, i.task) for i in analysis.action_items] == [
        ("Rushikesh Kasav", "Complete DPD validation.")
    ]
