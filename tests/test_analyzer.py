from meetingops_agent.analyzer import TranscriptAnalyzer
from meetingops_agent.models import Transcript


def test_extracts_only_explicit_action_items_with_evidence_confidence_and_mentions():
    transcript = Transcript(
        id="m1",
        title="Weekly Ops",
        date="2026-06-19",
        participants=["Aditya", "Rahul", "Priya"],
        text=(
            "Aditya will build the API by Friday. "
            "Rahul will finish the dashboard. "
            "Priya needs to contact dealers. "
            "We decided to launch the pilot next week. "
            "The blocker is missing CRM credentials."
        ),
        link="https://example.com/t/m1",
    )

    analysis = TranscriptAnalyzer(discord_user_mapping={"Aditya": "123456789"})._analyze_heuristically(transcript)

    assert [(a.owner, a.task, a.dueDate, a.confidence, a.evidence, a.discordMention) for a in analysis.action_items] == [
        ("Aditya", "Build the API", "Friday", 0.9, "Aditya will build the API by Friday.", "<@123456789>"),
        ("Rahul", "Finish the dashboard", "Not specified", 0.9, "Rahul will finish the dashboard.", None),
        ("Priya", "Contact dealers", "Not specified", 0.9, "Priya needs to contact dealers.", None),
    ]
    assert analysis.decisions == ["We decided to launch the pilot next week."]
    assert analysis.blockers == ["The blocker is missing CRM credentials."]
    assert "Aditya will build the API by Friday." not in analysis.summary


def test_does_not_invent_tasks_when_no_explicit_owner_statement():
    transcript = Transcript(
        id="m2",
        title="Notes",
        date=None,
        participants=[],
        text=(
            "The API is important. "
            "Dashboard performance is poor. "
            "Someone should improve analytics. "
            "Who can work on this? "
            "Maybe we can use Fireflies."
        ),
    )
    analysis = TranscriptAnalyzer()._analyze_heuristically(transcript)
    assert analysis.action_items == []
    assert analysis.decisions == []


def test_first_person_commitment_uses_fireflies_speaker_as_owner():
    transcript = Transcript(
        id="m3",
        title="Speaker Test",
        date=None,
        participants=["Aditya"],
        text="Aditya: I'll integrate Fireflies API by tomorrow. Rahul: I can take this.",
    )
    analysis = TranscriptAnalyzer(discord_user_mapping={"Aditya": "123"})._analyze_heuristically(transcript)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.owner == "Aditya"
    assert item.discordMention == "<@123>"
    assert item.task == "Integrate Fireflies API"
    assert item.dueDate == "Tomorrow"
    assert item.evidence == "Aditya: I'll integrate Fireflies API by tomorrow."


def test_direct_request_can_you_handle_becomes_high_confidence_assignment():
    transcript = Transcript(id="m5", title="Assign", date=None, participants=["Rahul"], text="Rahul, can you handle dashboard QA by Friday?")
    analysis = TranscriptAnalyzer(discord_user_mapping={"Rahul": "234"})._analyze_heuristically(transcript)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.owner == "Rahul"
    assert item.task == "Handle dashboard QA"
    assert item.dueDate == "Friday"
    assert item.confidence == 1.0
    assert item.discordMention == "<@234>"




def test_hinglish_assignments_extract_owner_due_evidence_and_mentions():
    transcript = Transcript(
        id="m6",
        title="Hinglish Standup",
        date=None,
        participants=["Aditya", "Rahul", "Priya"],
        text=(
            "Aditya kal tak Fireflies API integrate karega. "
            "Rahul dashboard screens is week complete karega. "
            "Priya ko dealer data prepare karna hai. "
            "Fireflies quota khatam hai. "
            "Hum Fireflies temporarily use karenge, ye final hai."
        ),
    )
    analysis = TranscriptAnalyzer(
        discord_user_mapping={"Aditya": "111", "Rahul": "222", "Priya": "333"}
    )._analyze_heuristically(transcript)

    assert [(a.owner, a.task, a.dueDate, a.discordMention, a.evidence) for a in analysis.action_items] == [
        ("Aditya", "Fireflies API integrate", "Tomorrow", "<@111>", "Aditya kal tak Fireflies API integrate karega."),
        ("Rahul", "Dashboard screens complete", "This week", "<@222>", "Rahul dashboard screens is week complete karega."),
        ("Priya", "Dealer data prepare", "Not specified", "<@333>", "Priya ko dealer data prepare karna hai."),
    ]
    assert analysis.blockers == ["Fireflies quota khatam hai."]
    assert analysis.decisions == ["Hum Fireflies temporarily use karenge, ye final hai."]


def test_hinglish_questions_and_suggestions_do_not_create_tasks():
    transcript = Transcript(
        id="m7",
        title="Noisy Hinglish",
        date=None,
        participants=["Aditya", "Rahul"],
        text=(
            "API improve karna chahiye. "
            "Kaun reporting pe kaam karega? "
            "Shayad Fireflies use kar sakte hain. "
            "Dashboard slow hai."
        ),
    )
    analysis = TranscriptAnalyzer()._analyze_heuristically(transcript)
    assert analysis.action_items == []
    assert analysis.decisions == []


def test_hinglish_first_person_commitment_uses_speaker():
    transcript = Transcript(
        id="m8",
        title="Speaker Hinglish",
        date=None,
        participants=["Aditya"],
        text="Aditya: Main API integration kal tak karunga.",
    )
    analysis = TranscriptAnalyzer(discord_user_mapping={"Aditya": "111"})._analyze_heuristically(transcript)
    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.owner == "Aditya"
    assert item.task == "API integration"
    assert item.dueDate == "Tomorrow"
    assert item.discordMention == "<@111>"


def test_direct_owner_you_have_to_assignment_extracts_task_and_due():
    transcript = Transcript(
        id="m10",
        title="Auth Work",
        date=None,
        participants=["Rushikesh"],
        text="Rushikesh you have to integrate auth APIs till Monday.",
    )

    analysis = TranscriptAnalyzer(discord_user_mapping={"Rushikesh": "444"})._analyze_heuristically(transcript)

    assert len(analysis.action_items) == 1
    item = analysis.action_items[0]
    assert item.owner == "Rushikesh"
    assert item.task == "Integrate auth APIs"
    assert item.dueDate == "Monday"
    assert item.discordMention == "<@444>"
    assert item.evidence == "Rushikesh you have to integrate auth APIs till Monday."


def test_structured_json_schema_uses_null_due_date_when_absent():
    transcript = Transcript(id="m4", title="JSON", date=None, participants=["Rahul"], text="Rahul will finish the dashboard.")
    analysis = TranscriptAnalyzer(discord_user_mapping={"Rahul": "234"})._analyze_heuristically(transcript)
    assert analysis.to_structured_json()["actionItems"] == [
        {
            "owner": "Rahul",
            "discordMention": "<@234>",
            "project": None,  # the heuristic path does not infer a workstream
            "task": "Finish the dashboard",
            "dueDate": None,
            "confidence": 0.9,
            "evidence": "Rahul will finish the dashboard.",
            "constraint": None,
        }
    ]


def test_fireflies_hindi_summary_action_items_are_used_for_noisy_transcripts():
    transcript = Transcript(
        id="m9",
        title="2nd test meet",
        date="2026-06-25 10:20 UTC",
        participants=["Rushikesh"],
        text=(
            "Rushikesh: E he मैंने बना दे मैंने बना दि सैंडेक सिर आवाज़ आ रही है मेरी आपको "
            "तुमने landing complete कर दिया हाँ Sir मैंने कम्प्लीट कर दिया ओके गुड अभी उसमे हमें "
            "authentication add करना है तो तुम उसपे एपी एज इंटिग्रेट करना शुरू कर 2 सारी "
            "ऑथेंटिक मुझे authentication ऑथोराइजेशन कॉप्लेट चाहिए Monday तक तुम मुझे Monday तक "
            "testing करके हैंड ऑफ कर देना मुझे ठीक है ओके Sir मैं मनडे तक सारे एपी एज इंटिग्रेट कर दूंगा"
        ),
        fireflies_summary={
            "overview": (
                "- **Landing Page:** पूरा हो चुका है।\n"
                "- **Authentication और API:** काम शुरू हो गया है।\n"
                "- **Authentication और Authorization:** दोनों पूरी करनी हैं।\n"
                "- **Testing और Handoff:** सोमवार तक खत्म करना है।"
            ),
            "action_items": (
                "\n**रुषिकेश**\n"
                "लैंडिंग पेज पर ऑथेंटिकेशन और ऑथोराइजेशन API को इंटीग्रेट करना। (00:10)\n"
                "सोमवार तक सभी API का टेस्टिंग पूरी कर कार्य सौंपना। (00:40)\n"
            ),
        },
    )

    analysis = TranscriptAnalyzer(discord_user_mapping={"Rushikesh": "444"})._analyze_heuristically(transcript)

    assert analysis.summary == [
        "Landing page development is complete.",
        "Authentication and API integration work has started.",
        "Authentication and Authorization need to be completed.",
        "Testing and handoff need to be completed by Monday.",
    ]
    expected_evidence = (
        "Rushikesh: E he मैंने बना दे मैंने बना दि सैंडेक सिर आवाज़ आ रही है मेरी आपको "
        "तुमने landing complete कर दिया हाँ Sir मैंने कम्प्लीट कर दिया ओके गुड अभी उसमे हमें "
        "authentication add करना है तो तुम उसपे एपी एज इंटिग्रेट करना शुरू कर 2 सारी "
        "ऑथेंटिक मुझे authentication ऑथोराइजेशन कॉप्लेट चाहिए Monday तक तुम मुझे Monday तक "
        "testing करके हैंड ऑफ कर देना मुझे ठीक है ओके Sir मैं मनडे तक सारे एपी एज इंटिग्रेट कर दूंगा"
    )
    assert [(a.owner, a.task, a.dueDate, a.discordMention, a.evidence) for a in analysis.action_items] == [
        (
            "Rushikesh",
            "Integrate Authentication and Authorization API on the landing page.",
            "Not specified",
            "<@444>",
            expected_evidence,
        ),
        (
            "Rushikesh",
            "Complete testing for all APIs and hand off the work.",
            "Monday",
            "<@444>",
            expected_evidence,
        ),
    ]
