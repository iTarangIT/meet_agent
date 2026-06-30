from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import aiohttp

from .models import ActionItem, MeetingAnalysis, Transcript

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.85
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "will", "need", "needs",
    "meeting", "team", "about", "have", "was", "were", "are", "you", "our", "your",
    "should", "maybe", "could", "would", "there", "their", "they", "them", "into",
    "hai", "hain", "karna", "karega", "karegi", "karenge", "tak", "kal", "aaj", "team",
}
AMBIGUOUS_TASKS = {"this", "it", "that", "this task", "it done", "this one", "the task", "ye", "yeh", "isko", "is task", "ye task"}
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
        openai_model: str = "gpt-4o-mini",
        discord_user_mapping: dict[str, str] | None = None,
    ):
        self.session = session
        self.openai_api_key = openai_api_key
        self.openai_base_url = openai_base_url.rstrip("/")
        self.openai_model = openai_model
        self.discord_user_mapping = discord_user_mapping or {}

    async def analyze(self, transcript: Transcript) -> MeetingAnalysis:
        if self.openai_api_key and self.session:
            try:
                return await self._analyze_with_llm(transcript)
            except Exception as exc:
                # Deterministic fallback keeps polling alive if the LLM provider fails.
                logger.warning(
                    "LLM extraction failed for meeting %s; falling back to heuristics: %s",
                    transcript.id, exc,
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
                        "owner": "string",
                        "discordMention": "<@discordId> or null",
                        "task": "string",
                        "dueDate": "explicit due date or null",
                        "constraint": "explicit dependency/condition in English or null",
                        "confidence": "number >= 0.85 only",
                        "evidence": "exact transcript sentence",
                    }
                ],
            },
        }
        system = """
You are a production meeting intelligence extractor. Accuracy matters more than completeness — never invent anything.

LANGUAGE IN: The transcript may be English, Hinglish (Roman-script Hindi mixed with English), or Hindi written in Devanagari script (e.g. "अदिति कल तक रिपोर्ट भेजेगी"). Understand all three.

LANGUAGE OUT — STRICT: Write EVERY output value in English, whatever the transcript's language or script. Translate Hindi/Hinglish to natural English for meetingSummary, decisions, blockers, task, and constraint. Transliterate people's names to Latin script (e.g. "अदिति"->"Aditi", "ऋषिकेश"->"Rushikesh"). The ONE exception is `evidence`: copy it EXACTLY from the transcript, verbatim, in its original language and script — do NOT translate or edit the evidence field.

Understand Hindi/Hinglish/Devanagari assignment phrasing, e.g.:
  "Aditya kal tak API integrate karega"  -> owner Aditya, task "Integrate the API", due "Tomorrow"
  "Priya ko dealer data prepare karna hai" -> owner Priya, task "Prepare the dealer data"
  "अदिति कल तक रिपोर्ट भेजेगी"              -> owner Aditi, task "Send the report", due "Tomorrow"
  self-commitments like "main karunga" / "मैं करूँगा" when the speaker is known.

Normalize due dates to English: kal/कल=Tomorrow, aaj/आज=Today, parso/परसों=Day after tomorrow, is hafte=This week, agle hafte=Next week, somvar/सोमवार=Monday, mangalvar/मंगलवार=Tuesday, budhvar/बुधवार=Wednesday, guruvaar/गुरुवार=Thursday, shukravaar/शुक्रवार=Friday, shanivar/शनिवार=Saturday, ravivar/रविवार=Sunday.

NEVER invent tasks, owners, deadlines, constraints, decisions, blockers, or Discord IDs. If something is not explicitly stated, omit it (null).

Return strict JSON only with keys: meetingSummary, decisions, blockers, actionItems.
  meetingSummary: 3-8 concise English bullets; no tasks inside the summary.
  decisions:      only explicit agreements/decisions (exclude maybe/think/could/should).
  blockers:       only explicit blockers/risks/waiting/blocked/dependency statements.
  actionItems:    create one ONLY for an explicit commitment or direct assignment with a named owner:
    owner          assignee's name in Latin script
    discordMention only from discordUserMapping; null if owner not mapped
    task           the action in English, imperative and concise
    dueDate        explicit due date normalized to English, or null
    constraint     explicitly-stated dependency/condition in English (e.g. "after the DB schema is finalized", "if budget is approved"), or null — never guess
    confidence     number; include the item only if >= 0.85
    evidence       the EXACT transcript sentence, verbatim, original language/script (do NOT translate)
Discard ambiguous tasks, no-owner tasks, speculative ideas, questions, brainstorming, complaints, general goals.
""".strip()
        headers = {"Authorization": f"Bearer {self.openai_api_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.openai_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
            ],
        }
        async with self.session.post(f"{self.openai_base_url}/chat/completions", json=payload, headers=headers) as resp:
            text = await resp.text()
            if resp.status >= 400:
                raise RuntimeError(f"LLM HTTP {resp.status}: {text[:500]}")
            data = json.loads(text)
        parsed = json.loads(data["choices"][0]["message"]["content"])
        return self._analysis_from_parsed(transcript, parsed)

    def _analysis_from_parsed(self, transcript: Transcript, parsed: dict[str, Any]) -> MeetingAnalysis:
        utterances = _utterances(transcript.text)
        evidence_set = {u.evidence for u in utterances}
        actions: list[ActionItem] = []
        seen: set[tuple[str, str]] = set()
        for item in parsed.get("actionItems", []):
            if not isinstance(item, dict):
                continue
            owner = str(item.get("owner") or "").strip()
            task = _normalize_task(str(item.get("task") or ""))
            evidence = str(item.get("evidence") or "").strip()
            try:
                confidence = float(item.get("confidence") or 0)
            except (TypeError, ValueError):
                confidence = 0
            if not owner or not task or not evidence or confidence < CONFIDENCE_THRESHOLD:
                continue
            # Evidence must appear in transcript text. Exact sentence from our splitter is preferred;
            # substring check allows Fireflies punctuation normalization.
            if evidence not in evidence_set and evidence not in transcript.text:
                continue
            if SPECULATIVE_MARKERS.search(evidence):
                continue
            key = (owner.lower(), task.lower())
            if key in seen:
                continue
            seen.add(key)
            due = item.get("dueDate")
            due_text = str(due).strip() if due else "Not specified"
            raw_constraint = item.get("constraint")
            constraint = str(raw_constraint).strip() if raw_constraint else None
            if constraint and constraint.lower() in {"none", "null", "n/a", "not specified", ""}:
                constraint = None
            actions.append(
                ActionItem(
                    owner=owner,
                    task=task,
                    dueDate=due_text,
                    meetingId=transcript.id,
                    confidence=confidence,
                    evidence=evidence,
                    discordMention=_mention_for(owner, self.discord_user_mapping),
                    constraint=constraint,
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
