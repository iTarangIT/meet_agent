from meetingops_agent.analyzer import DEVANAGARI, TranscriptAnalyzer, _mention_for
from meetingops_agent.models import Transcript


class FakeLLM:
    """Stands in for _chat_json: returns queued responses, records the prompts."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, system, user):
        self.calls.append((system, user))
        return self.responses.pop(0)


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


async def test_devanagari_output_triggers_a_translation_pass():
    """A Hindi-heavy transcript makes the model reply in Hindi despite the prompt.

    The translation pass is what restores the @mention: an owner of "आदित्य टाइल"
    matches nothing in discord_user_mapping, so it would post as a plain name.
    """
    hindi = {
        "meetingSummary": ["वेबसाइट पर चर्चा हुई"],
        "actionItems": [
            {"owner": "आदित्य टाइल", "project": "वेबसाइट", "task": "व्हाट्सएप बटन लागू करना"}
        ],
    }
    english = {
        "meetingSummary": ["The website was discussed"],
        "actionItems": [
            {"owner": "Aditya Tile", "project": "Website", "task": "Implement the WhatsApp button"}
        ],
    }
    analyzer = TranscriptAnalyzer(discord_user_mapping={"Aditya": "111"})
    analyzer._chat_json = FakeLLM(english)

    parsed = await analyzer._ensure_english(hindi, "m1")
    assert parsed == english
    assert len(analyzer._chat_json.calls) == 1

    analysis = analyzer._analysis_from_parsed(
        Transcript(id="m1", title="Meet", date=None, participants=["Aditya Tile"], text="..."), parsed
    )
    item = analysis.action_items[0]
    assert item.discordMention == "<@111>"  # only matchable once transliterated
    assert not DEVANAGARI.search(item.task + item.owner + (item.project or ""))


async def test_english_output_skips_the_translation_pass():
    english = {"actionItems": [{"owner": "Aditya", "task": "Ship it"}]}
    analyzer = TranscriptAnalyzer()
    analyzer._chat_json = FakeLLM()  # would IndexError if called
    assert await analyzer._ensure_english(english, "m1") == english
    assert analyzer._chat_json.calls == []


async def test_failed_translation_falls_back_to_the_original():
    hindi = {"actionItems": [{"owner": "आदित्य", "task": "काम करना"}]}

    async def boom(system, user):
        raise RuntimeError("LLM HTTP 500")

    analyzer = TranscriptAnalyzer()
    analyzer._chat_json = boom
    assert await analyzer._ensure_english(hindi, "m1") == hindi  # degraded, not lost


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
