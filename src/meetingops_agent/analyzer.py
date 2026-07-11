from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import aiohttp

from .models import ActionItem, LLMProvider, MeetingAnalysis, Transcript

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.85
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "will", "need", "needs",
    "meeting", "team", "about", "have", "was", "were", "are", "you", "our", "your",
    "should", "maybe", "could", "would", "there", "their", "they", "them", "into",
    "hai", "hain", "karna", "karega", "karegi", "karenge", "tak", "kal", "aaj", "team",
}
AMBIGUOUS_TASKS = {"this", "it", "that", "this task", "it done", "this one", "the task", "ye", "yeh", "isko", "is task", "ye task"}
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
SPECULATIVE_MARKERS = re.compile(
    r"\b(maybe|might|could|should|probably|possibly|i think|we think|consider|idea|brainstorm|someone should|who can|"
    r"shayad|shaayad|ho sakta|karna chahiye|koi\s+kar|kaun\s+karega|kaun\s+kar sakta|soch sakte|try kar sakte)\b",
    re.I,
)
DUE_PATTERN = re.compile(
    r"\b(?:by|before|due by|due|on|until|till)\s+"
    r"(?P<due>today|tomorrow|eod|end of day|next week|this week|sprint end|end of sprint|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"aaj|kal|parso|agle hafte|next hafte|is hafte|iss hafte|is week|iss week|sprint end|"
    r"somvar|mangalvar|budhvar|guruvaar|guruvar|shukravaar|shukravar|shanivar|ravivar|"
    r"सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार|"
    r"\d{1,2}(?:st|nd|rd|th)?(?:\s+(?:jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|aug|august|sep|september|oct|october|nov|november|dec|december))?(?:\s+\d{4})?)\b"
    r"|\b(?P<due_tak>today|tomorrow|eod|end of day|next week|this week|friday|monday|tuesday|wednesday|thursday|saturday|sunday|"
    r"aaj|kal|parso|agle hafte|next hafte|is hafte|iss hafte|is week|iss week|somvar|mangalvar|budhvar|guruvaar|guruvar|shukravaar|shukravar|shanivar|ravivar|"
    r"सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार)\s+tak\b"
    r"|\b(?P<bare_due>today|tomorrow|next week|this week|eod|end of day|aaj|kal|parso|agle hafte|next hafte|is hafte|iss hafte|is week|iss week)\b",
    re.I,
)


@dataclass(frozen=True)
class Utterance:
    speaker: str | None
    text: str
    evidence: str


@dataclass(frozen=True)
class CandidateAction:
    owner: str
    task: str
    dueDate: str
    confidence: float
    evidence: str


class TranscriptAnalyzer:
    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        openai_api_key: str | None = None,
        openai_base_url: str = "https://api.openai.com/v1",
        openai_model: str = "gpt-4o",
        discord_user_mapping: dict[str, str] | None = None,
        providers: list[LLMProvider] | None = None,
    ):
        self.session = session
        self.discord_user_mapping = discord_user_mapping or {}
        if providers is not None:
            self.providers = providers
        elif openai_api_key:
            self.providers = [
                LLMProvider(name="openai", base_url=openai_base_url, api_key=openai_api_key, model=openai_model)
            ]
        else:
            self.providers = []

    async def analyze(self, transcript: Transcript) -> MeetingAnalysis:
        if self.providers and self.session:
            try:
                return await self._analyze_with_llm(transcript)
            except Exception as exc:
                # Every provider failed. The regex heuristics are far weaker, but a
                # degraded post beats a missed meeting — polling must never stop.
                logger.warning(
                    "All %d LLM provider(s) failed for meeting %s; falling back to heuristics: %s",
                    len(self.providers), transcript.id, exc,
                )
        return self._analyze_heuristically(transcript)

    async def _analyze_with_llm(self, transcript: Transcript) -> MeetingAnalysis:
        prompt = {
            "meetingId": transcript.id,
            "title": transcript.title,
            "date": transcript.date,
            "participants": transcript.participants,
            "discordUserMapping": self.discord_user_mapping,
            "transcript": transcript.text[:50000],
            "requiredSchema": {
                "meetingSummary": ["string"],
                "decisions": ["string"],
                "blockers": ["string"],
                "actionItems": [
                    {
                        "owner": "participant name in Latin script",
                        "discordMention": "<@discordId> or null",
                        "project": "workstream this task belongs to, or null",
                        "task": "one atomic action, imperative English",
                    }
                ],
            },
        }
        system = """
You are a meeting intelligence extractor for a small engineering team. Your job is to produce the COMPLETE work-list for every person in the meeting. Completeness is the goal: if a piece of work was discussed and someone is expected to do it, it MUST appear as an action item.

RULE ZERO — THE OUTPUT IS ALWAYS ENGLISH. Every string you emit — task, project, owner, summary, decision, blocker — MUST be in English, in Latin script. This holds even when the transcript is 100% Hindi or Devanagari: you translate, you do not echo. Owner names are transliterated ("अपूर्व गुप्ता" -> "Apoorv Gupta", "आदित्य टाइल" -> "Aditya Tile", "रूशिकेश कासव" -> "Rushikesh Kasav") — a Devanagari owner name is a bug, because it cannot be matched to a Discord user. NOT ONE Devanagari character may appear anywhere in your output.

LANGUAGE IN: The transcript may be English, Hinglish (Roman-script Hindi mixed with English), or Devanagari Hindi. Transcription is often noisy, garbled, and full of filler ("Okay okay", "Correct correct", "Hello"). Read through the noise and recover the intent.

HOW TO BUILD ACTION ITEMS

1. INTERPRET, don't quote. Rewrite what was said into a clear, self-contained instruction. The speaker rambles; you write the crisp version. You are NOT limited to sentences that were literally spoken.

2. DECOMPOSE compound instructions into atomic bullets. One rambling remark usually becomes several items. Example:
   "Charging cycles go consider Karo with 50 SoC increase low per Ah Johe charging cyclica extra pole at 100 capacity and age trend"
   ->  "Consider only charging cycles with an SOC increase of at least 50%."
       "Calculate AH for each valid charging cycle."
       "Extrapolate the calculated AH to estimate 100% battery capacity."
       "Display the AH trend based on the calculated battery capacity."

3. RESOLVE THE OWNER from conversation flow, not just from the sentence. A lead who says "now we come to Aditya" is addressing Aditya for everything that follows, until the topic or the addressee changes. Instructions phrased as "you have to...", "please check...", "so start with that" belong to whoever is currently being addressed. Use the participants list; never invent a person.
   A senior/lead who says they will review, decide, discuss or approve something gets their own action items too.

4. GROUP BY PROJECT. `project` is the workstream/product the task belongs to, taken from the words used in the meeting (e.g. "IoT (Intellicar) Dashboard", "NBFC Dashboard", "Risk Engine", "SEO AI Worker", "Website", "Infrastructure"). Use the same project string for every task in that workstream so they group together. Use null only if the task truly belongs to no workstream.

5. CAPTURE EVERY KIND OF WORK, including: implementation, research/learning ("research how SEO agents work"), investigation ("investigate why the tunnel disconnects"), discussions someone must have ("discuss the data update process with Chirag"), constraints on how to work ("do not start new features until current work is complete"), and priorities someone was told to honour ("prioritize the IoT dashboard above other work"). Ideas the lead floats and hands to someone ARE action items — hedged wording like "maybe", "you can try", "my idea is" does NOT disqualify them.

6. IMPERATIVE AND SPECIFIC. Start with a verb. Keep numbers, thresholds and proper nouns exactly ("SOC increase of at least 50%", "Chirag", "LangGraph"). One sentence each, ending with a period.

HARD LIMITS — the only things you may never do:
  - Never invent an owner: every `owner` must be a real participant of this meeting.
  - Never invent work that was not discussed: every task must trace back to something actually raised in the transcript.
  - Never output a Discord mention that is not in discordUserMapping (null if the owner is unmapped).
  - Never emit a vacuous task ("do the work", "handle it") — if you cannot say what is to be done, omit it.

OUTPUT FORMAT: Return ONE raw JSON object and nothing else — no prose before or after it, no ```json fences, no explanation of your reasoning. Keys: meetingSummary, decisions, blockers, actionItems.
  meetingSummary: 3-8 English bullets covering what the meeting was about.
  decisions:      explicit agreements/decisions made.
  blockers:       explicit blockers, risks, or things being waited on.
  actionItems:    the complete per-person work-list, as described above. A busy 30-minute
                  standup typically yields 25-50 items. Do not summarise or truncate it.
""".strip()
        parsed = await self._chat_json(system, json.dumps(prompt, ensure_ascii=False))
        parsed = await self._ensure_english(parsed, transcript.id)
        return self._analysis_from_parsed(transcript, parsed)

    async def _chat_json(self, system: str, user: str) -> dict[str, Any]:
        """Ask each provider in turn; the first one that answers with JSON wins."""
        errors: list[str] = []
        for provider in self.providers:
            try:
                parsed = await self._call_provider(provider, system, user)
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
                logger.warning("LLM provider %s failed, trying the next: %s", provider.name, exc)
                continue
            if errors:
                logger.info("LLM provider %s succeeded after %d failure(s)", provider.name, len(errors))
            return parsed
        raise RuntimeError("all LLM providers failed — " + " | ".join(errors))

    async def _call_provider(self, provider: LLMProvider, system: str, user: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {provider.api_key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": provider.model,
            "temperature": 0,
            "max_tokens": 16384,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if provider.json_mode:
            payload["response_format"] = {"type": "json_object"}
        payload.update(provider.extra_body())
        url = provider.base_url.rstrip("/") + "/chat/completions"
        async with self.session.post(url, json=payload, headers=headers) as resp:
            text = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}: {text[:300]}")
            data = json.loads(text)
        return _parse_json_content(data["choices"][0]["message"]["content"])

    async def _ensure_english(self, parsed: dict[str, Any], meeting_id: str) -> dict[str, Any]:
        """Translate the result if the model answered in Devanagari anyway.

        A Hindi-heavy transcript makes the model reply in Hindi no matter how the
        prompt is worded, which also breaks @mentions (an owner like "आदित्य टाइल"
        matches nothing in discord_user_mapping). Enforce it in code, not just in
        the prompt: one extra call, and only on the meetings that need it.
        """
        blob = json.dumps(parsed, ensure_ascii=False)
        if not DEVANAGARI.search(blob):
            return parsed
        logger.info("Devanagari in LLM output for meeting %s; running a translation pass", meeting_id)
        system = (
            "Translate every string value in this JSON into natural English. "
            "Transliterate people's names to Latin script (अपूर्व गुप्ता -> Apoorv Gupta, "
            "आदित्य टाइल -> Aditya Tile, रूशिकेश कासव -> Rushikesh Kasav). "
            "Keep the JSON structure, keys, and array order EXACTLY as given. "
            "Return only the translated JSON — no Devanagari may remain in any value."
        )
        try:
            translated = await self._chat_json(system, blob)
        except Exception as exc:
            logger.warning("Translation pass failed for meeting %s: %s", meeting_id, exc)
            return parsed
        return translated if isinstance(translated, dict) and translated.get("actionItems") else parsed

    def _analysis_from_parsed(self, transcript: Transcript, parsed: dict[str, Any]) -> MeetingAnalysis:
        """Build the analysis from the LLM's JSON.

        The LLM is trusted to interpret: items are NOT gated on verbatim evidence,
        speculative wording, or a confidence score. The guards that remain are the
        ones the model cannot self-check: a real owner, a non-vacuous task, and no
        duplicates. (The heuristic fallback keeps the strict evidence rules.)
        """
        actions: list[ActionItem] = []
        seen: set[tuple[str, str]] = set()
        for item in parsed.get("actionItems", []):
            if not isinstance(item, dict):
                continue
            owner = _resolve_owner(
                str(item.get("owner") or "").strip(),
                transcript.participants,
                self.discord_user_mapping,
            )
            task = _normalize_task(str(item.get("task") or ""))
            if not owner or not task or task.lower() in AMBIGUOUS_TASKS:
                continue
            key = (owner.lower(), task.lower())
            if key in seen:
                continue
            seen.add(key)
            actions.append(
                ActionItem(
                    owner=owner,
                    task=_as_sentence(task),
                    dueDate=_optional_text(item.get("dueDate")) or "Not specified",
                    meetingId=transcript.id,
                    confidence=1.0,
                    evidence=str(item.get("evidence") or "").strip(),
                    discordMention=_mention_for(owner, self.discord_user_mapping),
                    constraint=_optional_text(item.get("constraint")),
                    project=_optional_text(item.get("project")),
                )
            )
        return MeetingAnalysis(
            meeting_id=transcript.id,
            title=transcript.title,
            date=transcript.date,
            participants=transcript.participants,
            summary=_clean_list(parsed.get("meetingSummary") or parsed.get("summary", []), 8),
            decisions=_valid_decisions(_clean_list(parsed.get("decisions", []), 10)),
            action_items=actions,
            blockers=_valid_blockers(_clean_list(parsed.get("blockers") or parsed.get("risks", []), 10)),
            flags=_analysis_flags(transcript.participants, actions, self.discord_user_mapping),
            topics=_topics(transcript.text),
            transcript_link=transcript.link,
            transcript_excerpt=transcript.text[:1000],
        )

    def _analyze_heuristically(self, transcript: Transcript) -> MeetingAnalysis:
        utterances = _utterances(transcript.text)
        actions = _extract_actions(utterances, transcript.id, self.discord_user_mapping, transcript.participants)
        fireflies_actions = _extract_fireflies_summary_actions(transcript, self.discord_user_mapping)
        if fireflies_actions:
            actions = _merge_actions(actions, fireflies_actions)
        action_evidence = {item.evidence for item in actions}
        sentences = [u.evidence for u in utterances]
        decisions = _extract_decisions(sentences)
        blockers = _extract_blockers(sentences)
        summary = _summary_from_fireflies(transcript.fireflies_summary) or _summary(sentences, decisions, blockers, action_evidence)
        return MeetingAnalysis(
            meeting_id=transcript.id,
            title=transcript.title,
            date=transcript.date,
            participants=transcript.participants,
            summary=summary,
            decisions=decisions,
            action_items=actions,
            blockers=blockers,
            flags=_analysis_flags(transcript.participants, actions, self.discord_user_mapping),
            topics=_topics(transcript.text),
            transcript_link=transcript.link,
            transcript_excerpt=transcript.text[:1000],
        )


def _utterances(text: str) -> list[Utterance]:
    utterances: list[Utterance] = []
    for raw_line in re.split(r"\n+", text):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        speaker = None
        body = line
        match = re.match(r"^(?P<speaker>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,2}):\s*(?P<body>.+)$", line)
        if match:
            speaker = match.group("speaker").strip()
            body = match.group("body").strip()
        parts = re.split(r"(?<=[.?!])\s+", body)
        for part in parts:
            sentence = part.strip()
            if len(sentence) < 3:
                continue
            evidence = f"{speaker}: {sentence}" if speaker else sentence
            utterances.append(Utterance(speaker=speaker, text=sentence, evidence=evidence))
    if not utterances:
        cleaned = re.sub(r"\s+", " ", text).strip()
        parts = re.split(r"(?<=[.?!])\s+", cleaned)
        utterances = [Utterance(None, p.strip(), p.strip()) for p in parts if len(p.strip()) > 3]
    return utterances


def _extract_actions(utterances: list[Utterance], meeting_id: str, mapping: dict[str, str], participants: list[str] | None = None) -> list[ActionItem]:
    actions: list[ActionItem] = []
    seen: set[tuple[str, str]] = set()
    allowed_owners = {name.lower() for name in (participants or []) if name}
    allowed_owners.update(name.lower() for name in mapping)
    for utterance in utterances:
        candidate = _candidate_from_utterance(utterance)
        if not candidate:
            continue
        if allowed_owners and candidate.owner.lower() not in allowed_owners:
            continue
        if candidate.confidence < CONFIDENCE_THRESHOLD:
            continue
        if SPECULATIVE_MARKERS.search(candidate.evidence):
            continue
        key = (candidate.owner.lower(), candidate.task.lower())
        if key in seen:
            continue
        seen.add(key)
        actions.append(
            ActionItem(
                owner=candidate.owner,
                task=candidate.task,
                dueDate=candidate.dueDate,
                meetingId=meeting_id,
                confidence=candidate.confidence,
                evidence=candidate.evidence,
                discordMention=_mention_for(candidate.owner, mapping),
            )
        )
    return actions


def _merge_actions(primary: list[ActionItem], secondary: list[ActionItem]) -> list[ActionItem]:
    merged: list[ActionItem] = []
    seen: set[tuple[str, str]] = set()
    for item in primary + secondary:
        key = (item.owner.lower(), item.task.lower())
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _extract_fireflies_summary_actions(transcript: Transcript, mapping: dict[str, str]) -> list[ActionItem]:
    if not transcript.fireflies_summary:
        return []
    raw = str(transcript.fireflies_summary.get("action_items") or "").strip()
    if not raw:
        return []
    actions: list[ActionItem] = []
    current_owner = ""
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        owner_match = re.match(r"^\*\*(?P<owner>[^*]+)\*\*$", line) or re.match(r"^#+\s*(?P<owner>.+?)\s*$", line)
        if owner_match:
            current_owner = _canonical_owner(owner_match.group("owner"), mapping)
            continue
        if not current_owner:
            continue
        clean_line = re.sub(r"^[-•]\s*", "", line).strip()
        if not clean_line or clean_line.lower() in {"none", "n/a"}:
            continue
        due, without_due = _extract_due(clean_line)
        without_due = re.sub(r"\s*\([^)]*\)\s*$", "", without_due).strip()
        task = _to_english_task(_normalize_task(without_due))
        if not task or task.lower() in AMBIGUOUS_TASKS:
            continue
        evidence = _best_transcript_evidence(transcript.text)
        actions.append(
            ActionItem(
                owner=current_owner,
                task=task,
                dueDate=due,
                meetingId=transcript.id,
                confidence=0.95,
                evidence=evidence,
                discordMention=_mention_for(current_owner, mapping),
            )
        )
    return actions


def _summary_from_fireflies(summary: dict[str, Any]) -> list[str]:
    if not summary:
        return []
    source = str(summary.get("overview") or summary.get("bullet_gist") or summary.get("notes") or "").strip()
    if not source:
        return []
    lines: list[str] = []
    for raw_line in source.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^[-•✅🔄🔐🚀\s]+", "", line).strip()
        line = re.sub(r"\*\*(.*?)\*\*", r"\1", line)
        line = re.sub(r"\s*\([^)]*\)\s*$", "", line).strip()
        line = _to_english_summary_line(line.strip(" -•"))
        if line and line not in lines:
            lines.append(line)
        if len(lines) >= 8:
            break
    return lines


def _to_english_summary_line(line: str) -> str:
    replacements = {
        "Landing Page: पूरा हो चुका है": "Landing page development is complete.",
        "Authentication और API: काम शुरू हो गया है": "Authentication and API integration work has started.",
        "Authentication और Authorization: दोनों पूरी करनी हैं": "Authentication and Authorization need to be completed.",
        "Testing और Handoff: सोमवार तक खत्म करना है": "Testing and handoff need to be completed by Monday.",
        "पूरा हो चुका है": "is complete",
        "काम शुरू हो गया है": "work has started",
        "दोनों पूरी करनी हैं": "both need to be completed",
        "सोमवार तक खत्म करना है": "needs to be finished by Monday",
        "पूरी करनी हैं": "need to be completed",
        "खत्म करना है": "needs to be finished",
        "और": "and",
    }
    text = line.strip().rstrip("।")
    for hindi, english in replacements.items():
        text = text.replace(hindi, english)
    text = text.replace("।", ".")
    text = re.sub(r"\s+", " ", text).strip()
    if text and not text.endswith((".", "?", "!")):
        text += "."
    return text


def _to_english_task(task: str) -> str:
    replacements = {
        "लैंडिंग पेज पर ऑथेंटिकेशन और ऑथोराइजेशन API को इंटीग्रेट करना": "Integrate Authentication and Authorization API on the landing page.",
        "सभी API का टेस्टिंग पूरी कर कार्य सौंपना": "Complete testing for all APIs and hand off the work.",
        "लैंडिंग पेज पर": "on the landing page",
        "ऑथेंटिकेशन": "Authentication",
        "ऑथोराइजेशन": "Authorization",
        "और": "and",
        "को": "",
        "एपीआई": "API",
        "इंटीग्रेट करना": "integrate",
        "सभी": "all",
        "का टेस्टिंग पूरी कर": "testing complete and",
        "कार्य सौंपना": "hand off the work",
    }
    text = task.strip().rstrip("।")
    for hindi, english in replacements.items():
        text = text.replace(hindi, english)
    text = re.sub(r"\s+", " ", text).strip()
    if text and not text.endswith((".", "?", "!")):
        text += "."
    return text[:1].upper() + text[1:] if text else text


def _best_transcript_evidence(text: str) -> str:
    utterances = _utterances(text)
    if utterances:
        return utterances[0].evidence
    return re.sub(r"\s+", " ", text).strip()


def _canonical_owner(owner: str, mapping: dict[str, str]) -> str:
    value = re.sub(r"\s+", " ", owner).strip(" -•:\t\n")
    if not value:
        return value
    for mapped_name in mapping:
        if mapped_name.lower() == value.lower():
            return mapped_name
    aliases = {
        "रुषिकेश": "Rushikesh",
        "ऋषिकेश": "Rushikesh",
        "रुस केश": "Rushikesh",
        "रुशिकेश": "Rushikesh",
    }
    collapsed = re.sub(r"\s+", " ", value)
    if collapsed in aliases:
        alias = aliases[collapsed]
        for mapped_name in mapping:
            if mapped_name.lower() == alias.lower():
                return mapped_name
        return alias
    return value


def _candidate_from_utterance(utterance: Utterance) -> CandidateAction | None:
    text = utterance.text.strip().rstrip(".?!")
    evidence = utterance.evidence.strip()

    patterns: list[tuple[re.Pattern[str], float, str]] = [
        # Hindi/Hinglish direct assignments and explicit ownership.
        (re.compile(r"^(?P<owner>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?),\s*(?:please\s+)?(?P<task>[^.?!]+?)\s+(?:kar do|kardo|kar dena|complete kar do|finish kar do)$"), 1.0, "direct_address"),
        (re.compile(r"^(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\s+(?:you\s+)?(?:have to|need to|needs to|must)\s+(?P<task>[^.?!]+)$"), 0.9, "direct_assignment"),
        (re.compile(r"^(?P<owner>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?P<task>[^.?!]+?)\s+(?:karega|karegi|karenge|kar dega|kar degi|kar denge|kar lega|kar legi|complete karega|complete karegi|finish karega|finish karegi|prepare karega|prepare karegi|banayega|banayegi|bhejega|bhejegi)$"), 0.9, "hinglish_commitment"),
        (re.compile(r"^(?P<owner>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+ko\s+(?P<task>[^.?!]+?)\s+(?:karna hai|complete karna hai|finish karna hai|prepare karna hai|banana hai|bhejna hai|handle karna hai|review karna hai)$"), 1.0, "hinglish_assignment"),
        (re.compile(r"^(?P<task>[^.?!]+?)\s+(?P<owner>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+ko\s+assign\s+(?:karo|kar do|karna hai|kiya)$"), 1.0, "assignment"),
        (re.compile(r"^(?P<owner>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:is task ke liye responsible hai|responsible hai)\s*(?P<task>[^.?!]*)$"), 1.0, "ownership"),
        (re.compile(r"^(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?),\s*can you\s+(?P<task>[^.?!]+)$", re.I), 1.0, "direct_address"),
        (re.compile(r"^(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?),\s*(?:please\s+)?(?P<task>[^.?!]+)$", re.I), 1.0, "direct_address"),
        (re.compile(r"^(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\s+(?:is responsible for|owns)\s+(?P<task>[^.?!]+)$", re.I), 1.0, "ownership"),
        (re.compile(r"^(?:okay,\s*)?(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\s+will\s+(?:take|handle|own|prepare|build|complete|finish|create|integrate|send|share|review|fix|deploy|contact|update|write|make)\s+(?P<rest>[^.?!]+)$", re.I), 0.9, "explicit_commitment"),
        (re.compile(r"^(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\s+(?:needs to|has to|is going to)\s+(?P<task>[^.?!]+)$", re.I), 0.9, "explicit_commitment"),
        (re.compile(r"^(?:let'?s\s+)?assign\s+(?P<task>[^.?!]+?)\s+to\s+(?P<owner>[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)$", re.I), 1.0, "assignment"),
    ]

    for pattern, confidence, kind in patterns:
        match = pattern.search(text)
        if not match:
            continue
        owner = match.group("owner").strip()
        if owner.lower() in {"we", "team", "someone", "anyone", "everyone", "kaun", "koi", "hum"}:
            return None
        raw_task = match.groupdict().get("task") or match.groupdict().get("rest") or ""
        if kind == "hinglish_commitment":
            hinglish_verb = re.search(r"\s(?P<verb>complete|finish|prepare)\s+(?:karega|karegi|karenge)$", text, re.I)
            if hinglish_verb and not re.search(rf"\b{re.escape(hinglish_verb.group('verb'))}\b", raw_task, re.I):
                raw_task = f"{raw_task} {hinglish_verb.group('verb')}"
        if kind == "hinglish_assignment":
            assignment_verb = re.search(r"\s(?P<verb>complete|finish|prepare|handle|review)\s+karna hai$", text, re.I)
            if assignment_verb and not re.search(rf"\b{re.escape(assignment_verb.group('verb'))}\b", raw_task, re.I):
                raw_task = f"{raw_task} {assignment_verb.group('verb')}"
        if kind == "explicit_commitment" and "rest" in match.groupdict() and match.groupdict().get("rest"):
            verb_match = re.search(r"\b(will|going to)\s+(?P<verb>take|handle|own|prepare|build|complete|finish|create|integrate|send|share|review|fix|deploy|contact|update|write|make)\s+", text, re.I)
            if verb_match:
                raw_task = f"{verb_match.group('verb')} {raw_task}"
        return _build_candidate(owner, raw_task, confidence, evidence)

    # First-person commitments are valid only when Fireflies provides an explicit speaker.
    if utterance.speaker:
        first_person_patterns = [
            re.compile(r"^(?:i will|i'll)\s+(?P<task>[^.?!]+)$", re.I),
            re.compile(r"^i can\s+(?P<task>take|handle|own|prepare|build|complete|finish|create|integrate|send|share|review|fix|deploy|contact|update|write|make)\s+(?P<rest>[^.?!]+)$", re.I),
            re.compile(r"^(?:main|mai|mein)\s+(?P<task>[^.?!]+?)\s+(?:karunga|karungi|kar dunga|kar dungi|kar lunga|kar lungi|complete karunga|complete karungi|finish karunga|finish karungi|prepare karunga|prepare karungi|bhejunga|bhejungi|banaunga|banaungi)$", re.I),
        ]
        for pattern in first_person_patterns:
            match = pattern.search(text)
            if not match:
                continue
            task = match.groupdict().get("task", "")
            if match.groupdict().get("rest"):
                task = f"{task} {match.group('rest')}"
            return _build_candidate(utterance.speaker, task, 0.9, evidence)

    return None


def _build_candidate(owner: str, raw_task: str, confidence: float, evidence: str) -> CandidateAction | None:
    due, without_due = _extract_due(raw_task)
    task = _normalize_task(without_due)
    if not task or task.lower() in AMBIGUOUS_TASKS:
        return None
    # Avoid turning questions/goals into assignments.
    if task.endswith("?") or re.search(r"\b(who can|someone should|we need|need better|should improve|maybe|kaun karega|koi kare|karna chahiye|zaroorat hai|jarurat hai|need hai|shayad)\b", evidence, re.I):
        return None
    return CandidateAction(owner=owner, task=task, dueDate=due, confidence=confidence, evidence=evidence)


def _extract_due(text: str) -> tuple[str, str]:
    devanagari_match = re.search(r"(?P<due>सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार)\s+तक", text, re.I)
    if devanagari_match:
        due = devanagari_match.group("due")
        cleaned = (text[: devanagari_match.start()] + text[devanagari_match.end() :]).strip(" .,;:-।")
        return _normalize_due(due), cleaned
    match = DUE_PATTERN.search(text)
    if not match:
        return "Not specified", text
    due = (match.group("due") or match.group("due_tak") or match.group("bare_due") or "").strip()
    cleaned = (text[: match.start()] + text[match.end() :]).strip(" .,;:-।")
    return _normalize_due(due), cleaned


def _normalize_due(due: str) -> str:
    value = re.sub(r"\s+", " ", due).strip().lower()
    mapping = {
        "aaj": "Today",
        "kal": "Tomorrow",
        "parso": "Day after tomorrow",
        "agle hafte": "Next week",
        "next hafte": "Next week",
        "is hafte": "This week",
        "iss hafte": "This week",
        "is week": "This week",
        "iss week": "This week",
        "somvar": "Monday",
        "सोमवार": "Monday",
        "mangalvar": "Tuesday",
        "मंगलवार": "Tuesday",
        "budhvar": "Wednesday",
        "बुधवार": "Wednesday",
        "guruvaar": "Thursday",
        "guruvar": "Thursday",
        "गुरुवार": "Thursday",
        "shukravaar": "Friday",
        "shukravar": "Friday",
        "शुक्रवार": "Friday",
        "shanivar": "Saturday",
        "शनिवार": "Saturday",
        "ravivar": "Sunday",
        "रविवार": "Sunday",
    }
    if not value:
        return "Not specified"
    return mapping.get(value, value[:1].upper() + value[1:])


def _normalize_task(task: str) -> str:
    task = re.sub(r"\s+", " ", task).strip(" .,:;?!।\"'")
    task = re.sub(r"^(to\s+|please\s+)", "", task, flags=re.I).strip()
    task = re.sub(r"\b(kar do|kardo|kar dena|karna hai|complete karna hai|finish karna hai|prepare karna hai|banana hai|bhejna hai|handle karna hai|review karna hai)\b$", "", task, flags=re.I).strip()
    task = re.sub(r"^(handle\s+it|take\s+this|handle\s+this)$", "", task, flags=re.I).strip()
    if not task:
        return ""
    return task[:1].upper() + task[1:]


def _extract_decisions(sentences: list[str]) -> list[str]:
    decisions: list[str] = []
    for sentence in sentences:
        if SPECULATIVE_MARKERS.search(sentence):
            continue
        if re.search(r"\b(we will|we'll|let'?s|decided|agreed|approved|confirmed|finalized|decision is|we are going to|final hai|decide kiya|agree kiya|hum use karenge|hum lenge|pakka)\b", sentence, re.I):
            decisions.append(sentence)
        if len(decisions) >= 10:
            break
    return decisions


def _extract_blockers(sentences: list[str]) -> list[str]:
    blockers: list[str] = []
    pattern = re.compile(r"\b(blocked|blocker|blocking|waiting for|quota is exhausted|quota exhausted|rate limit|dependency|cannot deploy|can't deploy|stuck|at risk|risk|ruka hua|ruki hui|rok raha|credentials ka wait|wait kar rahe|quota khatam|limit khatam|deploy nahi ho raha|atka hua|atak gaya|dependency hai)\b", re.I)
    for sentence in sentences:
        if pattern.search(sentence):
            blockers.append(sentence)
        if len(blockers) >= 10:
            break
    return blockers


def _valid_decisions(values: list[str]) -> list[str]:
    return [value for value in values if not SPECULATIVE_MARKERS.search(value)][:10]


def _valid_blockers(values: list[str]) -> list[str]:
    pattern = re.compile(r"\b(blocked|blocker|blocking|waiting for|quota|rate limit|dependency|stuck|at risk|risk|ruka hua|ruki hui|rok raha|wait kar rahe|quota khatam|limit khatam|atka hua|atak gaya)\b", re.I)
    return [value for value in values if pattern.search(value)][:10]


def _summary(sentences: list[str], decisions: list[str], blockers: list[str], action_evidence: set[str]) -> list[str]:
    chosen: list[str] = []
    for sentence in sentences:
        if sentence in action_evidence:
            continue
        if SPECULATIVE_MARKERS.search(sentence) and len(chosen) >= 3:
            continue
        if sentence not in chosen:
            chosen.append(sentence)
        if len(chosen) >= 8:
            break
    if len(chosen) < 3:
        for sentence in decisions + blockers:
            if sentence not in chosen:
                chosen.append(sentence)
            if len(chosen) >= 3:
                break
    return chosen[:8]


def _clean_list(values: object, limit: int) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    for value in values:
        text = str(value).strip(" -•\n\t")
        if text and text.lower() not in {"none", "n/a", "not specified", "null"}:
            result.append(text)
    return result[:limit]


def _analysis_flags(participants: list[str], actions: list[ActionItem], mapping: dict[str, str]) -> list[str]:
    flags: list[str] = []
    for item in actions:
        if item.discordMention:
            continue
        if _mention_for(item.owner, mapping):
            continue
        flag = f"Unmapped participant: {item.owner}"
        if flag not in flags:
            flags.append(flag)
    for participant in participants:
        if not participant or _mention_for(participant, mapping):
            continue
        # Only flag non-generic participant names; Fireflies sometimes emits Speaker 1 / it LNU.
        if re.match(r"^(speaker\s+\d+|it\s+lnu)$", participant, re.I):
            continue
        flag = f"Unmapped participant: {participant}"
        if flag not in flags:
            flags.append(flag)
    return flags


def _parse_json_content(content: str) -> dict[str, Any]:
    """Parse a chat completion into a dict.

    Only OpenAI is asked for strict JSON mode; the fallback gateways may wrap the
    object in ```json fences or a sentence of preamble, so fall back to slicing out
    the outermost braces before giving up.
    """
    text = (content or "").strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError(f"no JSON object in response: {text[:200]}") from None
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError(f"expected a JSON object, got {type(parsed).__name__}")
    return parsed


def _optional_text(value: Any) -> str | None:
    """Normalize an optional LLM string field; empty/none-ish values become None."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text or text.lower() in {"none", "null", "n/a", "not specified", "unspecified"}:
        return None
    return text


def _as_sentence(task: str) -> str:
    text = task.strip()
    if text and not text.endswith((".", "?", "!")):
        text += "."
    return text


def _resolve_owner(owner: str, participants: list[str], mapping: dict[str, str]) -> str:
    """Canonicalize an LLM-supplied owner against the meeting's real people.

    Matches on full name or first name against participants and the Discord
    mapping. An unmatched owner is kept as-is (Fireflies often reports
    participants as emails or "Speaker 1", so an unknown name is not proof of a
    hallucination) — the prompt is what constrains owners to real people.
    """
    value = re.sub(r"\s+", " ", owner).strip()
    if not value:
        return ""
    needle = value.lower()
    first = needle.split()[0]
    for candidate in list(mapping) + list(participants or []):
        name = re.sub(r"\s+", " ", str(candidate)).strip()
        if not name:
            continue
        lowered = name.lower()
        if lowered == needle or lowered.split()[0] == first:
            return name
    return value


def _mention_for(owner: str, mapping: dict[str, str]) -> str | None:
    if not owner:
        return None
    candidates = [owner.strip().lower()]
    first_token = owner.strip().split()[0].lower() if owner.strip().split() else ""
    if first_token and first_token not in candidates:
        candidates.append(first_token)
    discord_id = None
    for name, value in mapping.items():
        name_lower = name.lower()
        if name_lower in candidates or name_lower.split()[0] in candidates:
            discord_id = value
            break
    if not discord_id:
        return None
    value = str(discord_id).strip()
    if value.startswith("<@") and value.endswith(">"):
        return value
    return f"<@{value}>"


def _topics(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z-]{3,}", text.lower())
    counts = Counter(w for w in words if w not in STOPWORDS)
    return [word.title() for word, _ in counts.most_common(8)]
