#!/usr/bin/env python3
"""Create a reviewable ranking of phrase-matching videos from header.njk.

Existing and fallback video transcripts are retrieved through RapidAPI
Transcriptor using ``YOUTUBE_TRANSCRIPTOR_KEY``. Google YouTube Data API search
uses ``YOUTUBE_API_KEY`` and runs only when no existing video qualifies. Keys
may be set in the environment or project ``.env``. The script writes a review
report and never edits header.njk.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HEADER = ROOT / "_includes" / "header.njk"
DEFAULT_REPORT = ROOT / "phrase-video-review.html"
DEFAULT_CACHE = ROOT / ".cache" / "phrase-video-review"
DEFAULT_LOCAL_TRANSCRIPTS = ROOT / "assets" / "transcripts"
YOUTUBE_SEARCH_ENDPOINT = "https://www.googleapis.com/youtube/v3/search"

# Small, transparent concept groups provide a conservative lexical relevance
# estimate without sending public-video transcripts to an external model.
CONCEPTS: dict[str, set[str]] = {
    "authority": {
        "authority", "authoritative", "control", "command", "comply",
        "compliance", "obey", "obedience", "order", "power", "rule",
    },
    "rights_and_law": {
        "amendment", "basis", "constitutional", "constitution", "law",
        "legal", "legality", "right", "rights", "statute", "warrant",
    },
    "explanation": {
        "answer", "clarify", "clarification", "explain", "explained",
        "explanation", "justify", "justification", "reason", "why",
    },
    "dismissal": {
        "argue", "argument", "debate", "dismiss", "dismissive", "ignore",
        "listen", "respond", "response", "talk", "question", "questions",
    },
    "threat_or_force": {
        "arrest", "force", "harm", "hurt", "jail", "threat", "threaten",
        "threatening", "violence", "violent",
    },
    "escalation": {
        "aggressive", "escalate", "escalation", "physical", "resist",
        "resisting", "detain", "detention", "hands",
    },
    "blame": {
        "blame", "caused", "fault", "responsibility", "responsible",
        "yourself",
    },
    "suspicion": {
        "paranoid", "profile", "profiling", "suspicion", "suspicious",
        "terrorist", "threat", "weird",
    },
    "transparency": {
        "disclose", "honest", "information", "open", "transparent",
        "transparency", "withhold",
    },
    "trust_and_fairness": {
        "accountability", "believe", "fair", "fairness", "misconduct",
        "trust", "unfair",
    },
    "procedure": {
        "policy", "procedure", "procedural", "routine", "standard",
        "usual",
    },
    "safety": {
        "danger", "nervous", "safe", "safety", "scared", "worry", "fear",
    },
    "interference": {
        "impede", "impeding", "investigation", "obstruct", "obstruction",
        "interfere", "interference",
    },
    "profiling": {
        "bias", "discriminate", "discrimination", "profile", "profiling",
        "race", "racial",
    },
}
PHRASE_STOP_WORDS = {
    "a", "an", "and", "are", "be", "being", "but", "do", "does", "did",
    "for", "from", "here", "how", "i", "in", "is", "it", "me", "my", "no",
    "not", "of", "on", "or", "our", "over", "that", "the", "then", "this",
    "to", "us", "we", "what", "when", "where", "who", "why", "with", "you",
    "your",
}

POLICE_ROLE_LABEL = re.compile(
    r"(?i)(?:^|[\s.!?])(?:police(?:\s+officer)?|officer|deputy|sergeant|"
    r"sheriff|trooper|constable)\s*:"
)
NON_POLICE_ROLE_LABEL = re.compile(
    r"(?i)(?:^|[\s.!?])(?:civilian|public|citizen|narrator|commentator)\s*:"
)
POLICE_SELF_IDENTIFICATION = re.compile(
    r"(?i)\b(?:i am|i'm|this is)\s+(?:a|an)?\s*"
    r"(?:police officer|officer|deputy|sergeant|sheriff|trooper|constable)\b"
)
POLICE_COMMANDS = (
    re.compile(r"(?i)\byou(?:'re| are) under arrest\b"),
    re.compile(r"(?i)\byou(?:'re| are) being detained\b"),
    re.compile(r"(?i)\bstep out of (?:the )?(?:car|vehicle)\b"),
    re.compile(r"(?i)\bput your hands\b"),
    re.compile(r"(?i)\bgive me your (?:id|identification)\b"),
    re.compile(r"(?i)\bi need you to\b"),
)
NARRATOR_CUES = (
    re.compile(r"(?i)\bwelcome back\b"),
    re.compile(r"(?i)\bin this video\b"),
    re.compile(r"(?i)\bas you can see\b"),
    re.compile(r"(?i)\bthe (?:police )?officer (?:says|said|tells|told)\b"),
    re.compile(r"(?i)\bi (?:asked|ask) the (?:police )?officer\b"),
    re.compile(r"(?i)\blet's watch\b"),
)


class MarkupNode:
    def __init__(
        self,
        tag: str,
        attrs: dict[str, str | None] | None = None,
        parent: MarkupNode | None = None,
    ) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.parent = parent
        self.children: list[MarkupNode | str] = []


class HeaderTreeParser(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = MarkupNode("document")
        self.stack = [self.root]

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() == "li":
            for index in range(len(self.stack) - 1, 0, -1):
                if self.stack[index].tag.lower() == "li":
                    if any(
                        node.tag.lower() in {"ol", "ul"}
                        for node in self.stack[index + 1:]
                    ):
                        break
                    del self.stack[index:]
                    break
        node = MarkupNode(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag.lower() not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.stack[-1].children.append(
            MarkupNode(tag, dict(attrs), self.stack[-1])
        )

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag.lower() == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def descendants(node: MarkupNode) -> Iterable[MarkupNode]:
    for child in node.children:
        if isinstance(child, MarkupNode):
            yield child
            yield from descendants(child)


def has_class(node: MarkupNode, class_name: str) -> bool:
    return class_name in (node.attrs.get("class") or "").split()


def text_content(
    node: MarkupNode, excluded_classes: set[str] | None = None
) -> str:
    excluded_classes = excluded_classes or set()
    parts: list[str] = []

    def visit(current: MarkupNode) -> None:
        if any(has_class(current, class_name) for class_name in excluded_classes):
            return
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            else:
                visit(child)

    visit(node)
    return " ".join(" ".join(parts).split())


def nodes_with_class(node: MarkupNode, class_name: str) -> list[MarkupNode]:
    return [child for child in descendants(node) if has_class(child, class_name)]


def first_node_with_class(node: MarkupNode, class_name: str) -> MarkupNode | None:
    return next(
        (child for child in descendants(node) if has_class(child, class_name)),
        None,
    )


def phrase_from_node(li: MarkupNode) -> str:
    candidates: list[str] = []
    term = first_node_with_class(li, "term")
    if term:
        candidates.append(text_content(term, {"video_list"}))
    title = first_node_with_class(li, "title")
    if title:
        phrase_span = next(
            (
                node for node in descendants(title)
                if node.tag.lower() == "span" and has_class(node, "title")
            ),
            None,
        )
        if phrase_span:
            candidates.append(
                text_content(phrase_span, {"video_icon", "video_list"})
            )
        phrase_link = next(
            (
                node for node in descendants(title)
                if node.tag.lower() == "a"
                and has_class(node, "video")
                and not has_class(node, "video_icon")
                and not has_ancestor_class(node, "video_list")
            ),
            None,
        )
        if phrase_link:
            candidates.append(text_content(phrase_link))
        candidates.append(text_content(title, {"video_icon", "video_list"}))

    for candidate in candidates:
        phrase = re.sub(r"\([^)]*\)", " ", candidate)
        phrase = re.sub(r"\bnew\b\s*$", "", phrase, flags=re.IGNORECASE)
        phrase = re.sub(r"\s+([,?.!;:])", r"\1", phrase)
        phrase = re.sub(r"\s+", " ", phrase).strip(
            " \t\r\n“”\"'‘’.,:;?!"
        )
        if phrase:
            return phrase
    return ""


def phrase_options_from_title(phrase: str) -> list[str]:
    parts = re.split(r"[”\"]\s*,\s*[“\"]", phrase)
    if len(parts) == 1:
        return [phrase]
    return [
        part.strip(" \t\r\n“”\"'‘’.,:;?!")
        for part in parts
        if part.strip(" \t\r\n“”\"'‘’.,:;?!")
    ]


def has_ancestor_class(node: MarkupNode, class_name: str) -> bool:
    parent = node.parent
    while parent is not None:
        if has_class(parent, class_name):
            return True
        parent = parent.parent
    return False


def field_text(li: MarkupNode, class_name: str) -> str:
    node = first_node_with_class(li, class_name)
    return text_content(node) if node else ""


def parse_youtube_time(value: str | None) -> int:
    if not value:
        return 0
    value = value.strip()
    if value.isdigit():
        return int(value)
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value)
    if not match:
        return 0
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def youtube_timestamp_seconds(url: str) -> int | None:
    value = parse_qs(urlparse(url).query).get("t", [None])[0]
    return parse_youtube_time(value) if value is not None else None


def youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":")[0]
    if host in {"youtu.be", "www.youtu.be"}:
        return parsed.path.strip("/").split("/")[0] or None
    query_id = parse_qs(parsed.query).get("v", [None])[0]
    if query_id:
        return query_id
    if host.endswith("youtube.com"):
        parts = parsed.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] in {"embed", "shorts", "live"}:
            return parts[1]
    return None


def find_phrase_items(header_path: Path) -> list[PhraseItem]:
    parser = HeaderTreeParser()
    parser.feed(header_path.read_text(encoding="utf-8"))
    phrase_list = next(
        (
            node
            for node in descendants(parser.root)
            if node.tag.lower() == "ol" and node.attrs.get("id") == "phrases"
        ),
        None,
    )
    if phrase_list is None:
        raise ValueError(f"No <ol id='phrases'> was found in {header_path}")

    items: list[PhraseItem] = []
    for node in phrase_list.children:
        if not isinstance(node, MarkupNode) or node.tag.lower() != "li":
            continue
        phrase = phrase_from_node(node)
        if not phrase:
            continue
        candidates: list[VideoCandidate] = []
        for video_list in nodes_with_class(node, "video_list"):
            for anchor in descendants(video_list):
                if anchor.tag.lower() != "a":
                    continue
                label = text_content(anchor).strip()
                href = anchor.attrs.get("href")
                if not href or not re.fullmatch(r"\d+", label):
                    continue
                video_id = youtube_video_id(href)
                if not video_id:
                    continue
                candidates.append(
                    VideoCandidate(
                        video_id=video_id,
                        url=href,
                        title=anchor.attrs.get("title") or "",
                        source="existing",
                        source_rank=len(candidates),
                        timestamp_seconds=youtube_timestamp_seconds(href),
                    )
                )
        icon = next(
            (
                anchor
                for anchor in descendants(node)
                if anchor.tag.lower() == "a"
                and has_class(anchor, "video_icon")
                and anchor.attrs.get("href")
            ),
            None,
        )
        items.append(
            PhraseItem(
                index=len(items) + 1,
                phrase=phrase,
                translation=field_text(node, "translation"),
                subtext=field_text(node, "subtext"),
                long_term_damage=field_text(node, "long-term-damage"),
                icon_url=icon.attrs.get("href", "") if icon else "",
                candidates=candidates,
                phrase_options=phrase_options_from_title(phrase),
            )
        )
    return items


@dataclass
class VideoCandidate:
    video_id: str
    url: str
    title: str = ""
    source: str = "existing"
    source_rank: int = 0
    timestamp_seconds: int | None = None


@dataclass
class MatchEvidence:
    matched_phrase: str
    start_seconds: float
    excerpt: str
    speaker_status: str
    speaker_reason: str
    definition_score: float
    phrase_match_score: float
    exact_match: bool
    matched_concepts: list[str] = field(default_factory=list)
    required_concepts: list[str] = field(default_factory=list)

    @property
    def qualifies(self) -> bool:
        return self.speaker_status in {"likely_police", "police_inferred"} and (
            self.definition_score >= 0.25
            and len(self.matched_concepts) >= min(2, len(self.required_concepts))
            and (self.exact_match or self.phrase_match_score >= 0.5)
        )

    @property
    def is_rankable(self) -> bool:
        return self.speaker_status != "not_police" and (
            self.exact_match
            or (
                self.phrase_match_score >= 0.5
                and self.definition_score > 0
            )
        )

    @property
    def ranking_score(self) -> float:
        speaker_score = {
            "likely_police": 1.0,
            "police_inferred": 0.75,
            "uncertain": 0.4,
            "not_police": 0.0,
        }[self.speaker_status]
        return (
            0.45 * self.phrase_match_score
            + 0.40 * self.definition_score
            + 0.15 * speaker_score
        )


@dataclass
class CandidateResult:
    candidate: VideoCandidate
    status: str
    evidence: MatchEvidence | None = None
    error: str = ""
    transcript_title: str = ""


@dataclass
class PhraseItem:
    index: int
    phrase: str
    translation: str
    subtext: str
    long_term_damage: str
    icon_url: str
    candidates: list[VideoCandidate]
    phrase_options: list[str] = field(default_factory=list)
    results: list[CandidateResult] = field(default_factory=list)
    fallback_status: str = "not_needed"

    @property
    def exact_phrases(self) -> list[str]:
        return self.phrase_options or [self.phrase]

    @property
    def definition(self) -> str:
        return " ".join(
            part for part in (
                self.translation, self.subtext, self.long_term_damage
            ) if part
        )

    @property
    def qualified_results(self) -> list[CandidateResult]:
        return sorted(
            (
                result for result in self.results
                if result.status == "qualified" and result.evidence
            ),
            key=self._result_rank,
        )

    @staticmethod
    def _result_rank(result: CandidateResult) -> tuple[float, float, float, int]:
        assert result.evidence is not None
        return (
            -result.evidence.ranking_score,
            -result.evidence.phrase_match_score,
            -result.evidence.definition_score,
            result.candidate.source_rank,
        )

    @property
    def ranked_results(self) -> list[CandidateResult]:
        return sorted(
            (
                result for result in self.results
                if result.status in {"qualified", "ranked_match"}
                and result.evidence
            ),
            key=self._result_rank,
        )

    @property
    def recommended_result(self) -> CandidateResult | None:
        return self.ranked_results[0] if self.ranked_results else None


@dataclass(frozen=True)
class TranscriptSegment:
    text: str
    start: float
    duration: float


class TranscriptUnavailable(Exception):
    pass


class ExternalServiceError(Exception):
    pass


class RapidApiTranscriptFetcher:
    endpoint = "https://youtube-transcriptor.p.rapidapi.com/transcript"
    host = "youtube-transcriptor.p.rapidapi.com"

    def __init__(
        self,
        api_key: str | None,
        cache_dir: Path,
        local_transcripts_dir: Path,
        local_only: bool = False,
        pause_seconds: float = 0.15,
    ) -> None:
        self.api_key = api_key
        self.local_only = local_only
        self.local_transcripts: dict[str, Path] = {}
        if local_transcripts_dir.is_dir():
            for path in local_transcripts_dir.rglob("*.json"):
                self.local_transcripts.setdefault(path.stem, path)
        self.cache_dir = cache_dir / "rapidapi-transcripts"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.pause_seconds = pause_seconds
        self.last_request = 0.0

    def fetch(self, video_id: str) -> list[TranscriptSegment]:
        local_path = self.local_transcripts.get(video_id)
        if local_path:
            try:
                payload = json.loads(local_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise TranscriptUnavailable(
                    f"Local transcript is unreadable ({local_path}): {exc}"
                ) from exc
            try:
                segments = self._parse_response(payload)
            except TranscriptUnavailable:
                segments = []
            if segments:
                return segments

        cache_file = self.cache_dir / f"{video_id}.json"
        if cache_file.exists():
            return self._read_cache(cache_file)
        if self.local_only:
            raise TranscriptUnavailable(
                f"No timestamped local transcript was found for {video_id}."
            )
        if not self.api_key:
            raise TranscriptUnavailable(
                f"No local transcript or RapidAPI key is available for {video_id}."
            )

        delay = self.pause_seconds - (time.monotonic() - self.last_request)
        if delay > 0:
            time.sleep(delay)
        self.last_request = time.monotonic()
        request = Request(
            f"{self.endpoint}?{urlencode({'video_id': video_id, 'lang': 'en'})}",
            headers={
                "x-rapidapi-key": self.api_key,
                "x-rapidapi-host": self.host,
            },
        )
        response_data: object
        for attempt in range(4):
            try:
                with urlopen(request, timeout=60) as response:
                    response_data = json.loads(response.read().decode("utf-8"))
                break
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429 and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                if exc.code in {400, 404, 422}:
                    raise TranscriptUnavailable(
                        f"Transcriptor returned HTTP {exc.code}: {detail[:300]}"
                    ) from exc
                if exc.code in {401, 403}:
                    raise ExternalServiceError(
                        "RapidAPI Transcriptor rejected the credentials or "
                        f"subscription (HTTP {exc.code}): {detail[:300]}"
                    ) from exc
                raise ExternalServiceError(
                    f"RapidAPI Transcriptor returned HTTP {exc.code}: {detail[:300]}"
                ) from exc
            except (URLError, TimeoutError) as exc:
                reason = exc.reason if isinstance(exc, URLError) else exc
                raise ExternalServiceError(
                    f"RapidAPI Transcriptor request failed for {video_id}: {reason}"
                ) from exc
            except json.JSONDecodeError as exc:
                raise ExternalServiceError(
                    "RapidAPI Transcriptor returned invalid JSON."
                ) from exc
        else:
            raise ExternalServiceError(
                f"RapidAPI Transcriptor rate limit persisted for video {video_id}."
            )

        segments = self._parse_response(response_data)
        if not segments:
            raise TranscriptUnavailable(
                "Transcriptor returned no timestamped transcript segments."
            )
        cache_file.write_text(
            json.dumps(
                [
                    {"text": segment.text, "start": segment.start,
                     "duration": segment.duration}
                    for segment in segments
                ],
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
        return segments

    @staticmethod
    def _parse_response(payload: object) -> list[TranscriptSegment]:
        if isinstance(payload, dict):
            message = str(payload.get("message") or payload.get("error") or "")
            if message:
                lowered = message.casefold()
                if any(term in lowered for term in (
                    "not subscribed", "invalid api", "unauthorized",
                    "quota", "rate limit",
                )):
                    raise ExternalServiceError(
                        f"RapidAPI Transcriptor error: {message[:300]}"
                    )
                raise TranscriptUnavailable(
                    f"Transcriptor did not return a transcript: {message[:300]}"
                )
            record = payload
        elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
            record = payload[0]
        else:
            raise TranscriptUnavailable("Transcriptor returned an unexpected response.")

        raw_segments = record.get("transcription")
        if not isinstance(raw_segments, list):
            raise TranscriptUnavailable(
                "Transcriptor response has no timestamped transcription array."
            )
        parsed: list[TranscriptSegment] = []
        for entry in raw_segments:
            if not isinstance(entry, dict):
                continue
            text = html.unescape(
                str(entry.get("subtitle") or entry.get("text") or "")
            ).strip()
            start_value = next(
                (
                    entry[name]
                    for name in ("start", "startTime", "start_time", "offset")
                    if entry.get(name) is not None
                ),
                None,
            )
            if not text or start_value is None:
                continue
            try:
                start = float(start_value)
                duration = float(entry.get("duration", entry.get("dur", 0)) or 0)
            except (TypeError, ValueError):
                continue
            if start >= 0:
                parsed.append(TranscriptSegment(text, start, duration))
        return parsed

    @staticmethod
    def _read_cache(path: Path) -> list[TranscriptSegment]:
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
            return [
                TranscriptSegment(
                    text=str(value["text"]),
                    start=float(value["start"]),
                    duration=float(value.get("duration", 0)),
                )
                for value in values
            ]
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TranscriptUnavailable(
                f"Transcript cache is unreadable ({path}): {exc}"
            ) from exc


class YoutubeSearch:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(
        self,
        phrase: PhraseItem,
        max_results: int,
        page_token: str | None = None,
    ) -> tuple[list[VideoCandidate], str | None]:
        definition_text = " ".join((
            phrase.translation[:100],
            phrase.subtext[:100],
            phrase.long_term_damage[:100],
        ))
        exact_phrases = " | ".join(
            f'"{option}"' for option in phrase.exact_phrases
        )
        query = f"{exact_phrases} police bodycam {definition_text}"
        params = urlencode({
            "part": "snippet",
            "type": "video",
            "maxResults": max_results,
            "order": "relevance",
            "q": query,
            "key": self.api_key,
            **({"pageToken": page_token} if page_token else {}),
        })
        request_url = f"{YOUTUBE_SEARCH_ENDPOINT}?{params}"
        try:
            with urlopen(request_url, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                error_message = json.loads(detail).get("error", {}).get("message", "")
            except (json.JSONDecodeError, AttributeError):
                error_message = ""
            raise ExternalServiceError(
                f"YouTube Data API returned HTTP {exc.code}"
                + (f": {error_message}" if error_message else "")
            ) from exc
        except (URLError, TimeoutError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            raise ExternalServiceError(
                f"YouTube Data API request failed: {reason}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise ExternalServiceError(
                "YouTube Data API returned invalid JSON."
            ) from exc

        if "error" in payload:
            raise ExternalServiceError(
                f"YouTube Search API error: {payload['error'].get('message', payload['error'])}"
            )
        candidates: list[VideoCandidate] = []
        for rank, result in enumerate(payload.get("items", [])):
            video_id = result.get("id", {}).get("videoId")
            if not video_id:
                continue
            snippet = result.get("snippet", {})
            candidates.append(
                VideoCandidate(
                    video_id=video_id,
                    url=f"https://youtu.be/{video_id}",
                    title=(
                        f'{snippet.get("channelTitle", "")}: '
                        f'"{snippet.get("title", "")}"'
                    ).strip(": "),
                    source="youtube_search",
                    source_rank=rank,
                )
            )
        return candidates, payload.get("nextPageToken")


def normalized_tokens(text: str) -> list[str]:
    text = text.casefold().replace("’", "'").replace("‘", "'")
    return re.findall(r"[a-z0-9]+", text)


def find_exact_occurrences(
    phrase: str, segments: Sequence[TranscriptSegment]
) -> list[tuple[int, float]]:
    phrase_tokens = normalized_tokens(phrase)
    if not phrase_tokens:
        return []
    transcript_tokens: list[tuple[str, int, float]] = []
    for index, segment in enumerate(segments):
        transcript_tokens.extend(
            (token, index, segment.start)
            for token in normalized_tokens(segment.text)
        )
    length = len(phrase_tokens)
    matches: list[tuple[int, float]] = []
    for index in range(len(transcript_tokens) - length + 1):
        if [item[0] for item in transcript_tokens[index:index + length]] == phrase_tokens:
            matches.append(
                (transcript_tokens[index][1], transcript_tokens[index][2])
            )
    return matches


def stem_token(token: str) -> str:
    if len(token) > 5 and token.endswith("ies"):
        return token[:-3] + "y"
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > 4 and token.endswith(suffix):
            return token[:-len(suffix)]
    return token


def concepts_from_tokens(words: Iterable[str]) -> set[str]:
    tokens = {stem_token(token) for token in words}
    return {
        concept
        for concept, members in CONCEPTS.items()
        if tokens.intersection({stem_token(member) for member in members})
    }


def concepts_in(text: str) -> set[str]:
    return concepts_from_tokens(normalized_tokens(text))


def phrase_occurs_in_text(phrase: str, text: str) -> bool:
    phrase_tokens = normalized_tokens(phrase)
    text_tokens = normalized_tokens(text)
    length = len(phrase_tokens)
    return bool(length) and any(
        text_tokens[index:index + length] == phrase_tokens
        for index in range(len(text_tokens) - length + 1)
    )


def phrase_relevance_score(phrase: str, text: str, exact_match: bool) -> float:
    if exact_match:
        return 1.0
    phrase_tokens = {
        stem_token(token)
        for token in normalized_tokens(phrase)
        if token not in PHRASE_STOP_WORDS
    }
    if not phrase_tokens:
        return 0.0
    context_tokens = {
        stem_token(token) for token in normalized_tokens(text)
    }
    lexical_score = len(phrase_tokens & context_tokens) / len(phrase_tokens)
    phrase_concepts = concepts_from_tokens(phrase_tokens)
    context_concepts = concepts_in(text)
    concept_score = (
        len(phrase_concepts & context_concepts) / len(phrase_concepts)
        if phrase_concepts else 0.0
    )
    return max(lexical_score, concept_score)


def speaker_attribution(text: str) -> tuple[str, str]:
    if NON_POLICE_ROLE_LABEL.search(text):
        return "not_police", "Transcript context explicitly labels a civilian/public/narrator speaker."
    if POLICE_ROLE_LABEL.search(text):
        return "likely_police", "Transcript context explicitly labels a police speaker."
    if any(pattern.search(text) for pattern in NARRATOR_CUES):
        return "not_police", "Nearby dialogue contains a narrator or reported-speech cue."
    if POLICE_SELF_IDENTIFICATION.search(text):
        return "likely_police", "Nearby dialogue contains a police self-identification."
    command_count = sum(bool(pattern.search(text)) for pattern in POLICE_COMMANDS)
    if command_count >= 2:
        return "police_inferred", (
            "Nearby dialogue has multiple officer-style commands; attribution "
            "is inferred and should be confirmed by a reviewer."
        )
    return "uncertain", "Transcript context does not identify the speaker confidently."


def match_evidence(
    phrase: str,
    definition: str,
    segments: Sequence[TranscriptSegment],
    occurrence: tuple[int, float],
    window_seconds: float = 18.0,
    segment_starts: Sequence[float] | None = None,
) -> MatchEvidence:
    segment_index, timestamp = occurrence
    start = max(0.0, timestamp - window_seconds)
    end = timestamp + window_seconds
    if segment_starts is not None:
        nearby_start = bisect_left(segment_starts, start)
        nearby_end = bisect_right(segment_starts, end)
        nearby = segments[nearby_start:nearby_end]
    else:
        nearby = [
            segment for segment in segments
            if start <= segment.start <= end
        ]
    excerpt = " ".join(segment.text for segment in nearby)
    if not excerpt:
        excerpt = segments[segment_index].text

    exact_match = phrase_occurs_in_text(phrase, excerpt)
    phrase_score = phrase_relevance_score(phrase, excerpt, exact_match)
    required = concepts_in(definition)
    context_tokens = normalized_tokens(excerpt)
    phrase_tokens = normalized_tokens(phrase)
    if exact_match:
        for index in range(len(context_tokens) - len(phrase_tokens) + 1):
            if context_tokens[index:index + len(phrase_tokens)] == phrase_tokens:
                del context_tokens[index:index + len(phrase_tokens)]
                break
    context_concepts = concepts_from_tokens(context_tokens)
    matched = sorted(required & context_concepts)
    score = len(matched) / len(required) if required else 0.0
    speaker, reason = speaker_attribution(excerpt)
    return MatchEvidence(
        matched_phrase=phrase,
        start_seconds=timestamp,
        excerpt=excerpt,
        speaker_status=speaker,
        speaker_reason=reason,
        definition_score=score,
        phrase_match_score=phrase_score,
        exact_match=exact_match,
        matched_concepts=matched,
        required_concepts=sorted(required),
    )


def analyze_candidate(
    phrase: PhraseItem,
    candidate: VideoCandidate,
    transcript_fetcher: RapidApiTranscriptFetcher,
) -> CandidateResult:
    try:
        segments = transcript_fetcher.fetch(candidate.video_id)
    except TranscriptUnavailable as exc:
        return CandidateResult(candidate, "transcript_unavailable", error=str(exc))

    if not segments:
        return CandidateResult(
            candidate,
            "low_relevance",
            error="The accessible transcript contains no timestamped segments.",
        )
    segment_starts = [segment.start for segment in segments]
    if any(
        current > following
        for current, following in zip(segment_starts, segment_starts[1:])
    ):
        segment_starts = []
    if candidate.timestamp_seconds is not None and segment_starts:
        target_index = min(
            max(bisect_left(segment_starts, candidate.timestamp_seconds), 0),
            len(segments) - 1,
        )
        if (
            target_index > 0
            and abs(
                segment_starts[target_index - 1] - candidate.timestamp_seconds
            )
            < abs(segment_starts[target_index] - candidate.timestamp_seconds)
        ):
            target_index -= 1
        centers = [(target_index, segments[target_index].start)]
    else:
        centers = [
            (index, segment.start)
            for index, segment in enumerate(segments)
        ]
    evidences = [
        match_evidence(
            exact_phrase,
            phrase.definition,
            segments,
            center,
            segment_starts=segment_starts or None,
        )
        for exact_phrase in phrase.exact_phrases
        for center in centers
    ]
    evidence = max(
        evidences,
        key=lambda item: (
            item.is_rankable,
            item.ranking_score,
            item.exact_match,
        ),
    )
    if evidence.speaker_status == "not_police":
        status = "speaker_excluded"
    elif evidence.qualifies:
        status = "qualified"
    elif evidence.is_rankable:
        status = "ranked_match"
    else:
        status = "low_relevance"
    return CandidateResult(
        candidate,
        status,
        evidence=evidence,
        transcript_title=candidate.title,
    )


def timestamp_url(video_id: str, seconds: float) -> str:
    return f"https://youtu.be/{video_id}?t={max(0, int(seconds))}"


def run_analysis(
    items: list[PhraseItem],
    fetcher: RapidApiTranscriptFetcher,
    youtube_search: YoutubeSearch | None,
    max_search_results: int,
    max_fallback_searches: int,
) -> None:
    searches_used = 0
    for item in items:
        seen_ids: set[str] = set()
        for candidate in item.candidates:
            if candidate.video_id in seen_ids:
                continue
            seen_ids.add(candidate.video_id)
            item.results.append(analyze_candidate(item, candidate, fetcher))

        if any(
            result.status == "qualified" and result.candidate.source == "existing"
            for result in item.results
        ):
            continue
        if youtube_search is None:
            item.fallback_status = (
                "not_run_offline"
                if fetcher.local_only
                else "not_run_missing_api_key"
            )
            continue
        item.fallback_status = "searched_no_qualifying_match"
        page_token: str | None = None
        fallback_matches = 0
        search_rank_offset = 0
        while fallback_matches < 5:
            if searches_used >= max_fallback_searches:
                item.fallback_status = "search_limit_reached"
                break
            searches_used += 1
            try:
                fallback_candidates, next_page_token = youtube_search.search(
                    item, max_search_results, page_token
                )
            except ExternalServiceError as exc:
                item.fallback_status = f"search_error: {exc}"
                break
            for candidate in fallback_candidates:
                candidate.source_rank += search_rank_offset
                if candidate.video_id in seen_ids:
                    continue
                seen_ids.add(candidate.video_id)
                result = analyze_candidate(item, candidate, fetcher)
                item.results.append(result)
                if result.status == "qualified":
                    fallback_matches += 1
                    if fallback_matches == 5:
                        break
            search_rank_offset += len(fallback_candidates)
            if fallback_matches >= 5:
                item.fallback_status = "five_qualifying_videos_found"
                break
            if not next_page_token:
                break
            page_token = next_page_token
        if fallback_matches and item.fallback_status != "search_limit_reached":
            item.fallback_status = f"{fallback_matches}_qualifying_videos_found"


def clean_title(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip()


def html_escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def report_html(items: Sequence[PhraseItem], header_path: Path) -> str:
    body: list[str] = []
    for item in items:
        recommended = item.recommended_result
        if recommended and recommended.evidence:
            icon_url = timestamp_url(
                recommended.candidate.video_id,
                recommended.evidence.start_seconds,
            )
            icon_markup = (
                f'<a class="video_icon" href="{html_escape(icon_url)}">'
                f'<img alt="YouTube video" src="/assets/images/youtube_icon.png"></a>'
            )
        else:
            icon_url = item.icon_url
            icon_markup = (
                f'<a class="video_icon" href="{html_escape(icon_url)}">'
                f'<img alt="Current video" src="/assets/images/youtube_icon.png"></a>'
                if icon_url else "<em>No ranked transcript match found.</em>"
            )

        ranked_links: list[str] = []
        for number, result in enumerate(item.ranked_results, 1):
            assert result.evidence is not None
            url = timestamp_url(
                result.candidate.video_id, result.evidence.start_seconds
            )
            title = clean_title(result.candidate.title)
            tooltip = f'{title}' if title else result.candidate.video_id
            ranked_links.append(
                f'<a class="video" href="{html_escape(url)}" '
                f'title="{html_escape(tooltip)}" target="_blank" '
                f'rel="noopener noreferrer nofollow">{number}</a>'
            )
        list_markup = " | ".join(ranked_links) or "<em>No numbered links proposed.</em>"

        evidence_rows: list[str] = []
        for result in item.results:
            if result.evidence:
                evidence = result.evidence
                url = timestamp_url(
                    result.candidate.video_id, evidence.start_seconds
                )
                score = f"{evidence.definition_score:.0%}"
                phrase_score = f"{evidence.phrase_match_score:.0%}"
                phrase_kind = "Exact" if evidence.exact_match else "Semantic"
                rank_score = f"{evidence.ranking_score:.0%}"
                speaker = (
                    f"{evidence.speaker_status}: {evidence.speaker_reason}"
                )
                concepts = ", ".join(evidence.matched_concepts) or "none"
                evidence_rows.append(
                    "<tr>"
                    f"<td>{html_escape(result.status)}</td>"
                    f'<td><a href="{html_escape(url)}">{html_escape(result.candidate.video_id)}</a>'
                    f"<br>{html_escape(clean_title(result.candidate.title))}</td>"
                    f"<td>{phrase_kind}: {phrase_score}</td>"
                    f"<td>{score}<br>Concepts: {html_escape(concepts)}</td>"
                    f"<td>{rank_score}</td>"
                    f"<td>{html_escape(speaker)}</td>"
                    f"<td>{html_escape(evidence.excerpt)}</td>"
                    "</tr>"
                )
            else:
                evidence_rows.append(
                    "<tr>"
                    f"<td>{html_escape(result.status)}</td>"
                    f"<td>{html_escape(result.candidate.video_id)}"
                    f"<br>{html_escape(clean_title(result.candidate.title))}</td>"
                    "<td>—</td><td>—</td><td>—</td><td>—</td>"
                    f"<td>{html_escape(result.error)}</td>"
                    "</tr>"
                )
        body.append(
            f'<section class="phrase" id="phrase-{item.index}">'
            f"<h2>{item.index}. {html_escape(item.phrase)}</h2>"
            "<div class=\"draft\">"
            f"<p><strong>Proposed icon link:</strong> {icon_markup} "
            f'<a href="{html_escape(icon_url)}">{html_escape(icon_url)}</a></p>'
            f"<p><strong>Proposed numbered links:</strong> {list_markup}</p>"
            "</div>"
            f"<p><strong>Translation:</strong> {html_escape(item.translation)}</p>"
            f"<p><strong>Subtext:</strong> {html_escape(item.subtext)}</p>"
            f"<p><strong>Long-term damage:</strong> {html_escape(item.long_term_damage)}</p>"
            f"<p><strong>Fallback:</strong> {html_escape(item.fallback_status)}</p>"
            "<details><summary>Transcript matches and exclusions</summary>"
            "<table><thead><tr><th>Status</th><th>Video</th><th>Title phrase match</th>"
            "<th>Definition score</th><th>Rank score</th><th>Speaker assessment</th>"
            "<th>Transcript evidence</th></tr></thead>"
            f"<tbody>{''.join(evidence_rows) or '<tr><td colspan=\"7\">No candidates.</td></tr>'}</tbody>"
            "</table></details></section>"
        )

    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Phrase video review</title>"
        "<style>"
        "body{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem}"
        ".phrase{border-top:1px solid #bbb;padding:1rem 0}"
        ".draft{background:#f2f7fb;padding:.5rem 1rem}"
        ".video_icon img{width:24px;vertical-align:middle}"
        "table{border-collapse:collapse;width:100%;margin-top:.75rem}"
        "th,td{border:1px solid #ccc;padding:.5rem;text-align:left;vertical-align:top}"
        "td:last-child{max-width:36rem;white-space:pre-wrap}"
        "</style></head><body>"
        "<h1>Phrase video review</h1>"
        f"<p>Source: {html_escape(header_path)}</p>"
        "<p>This is a review draft only. It does not modify the source file. "
        "Rankings combine title-phrase relevance, definition concept overlap, "
        "and speaker evidence. Exact phrase matches score above semantic "
        "overlap; uncertain speaker attribution lowers the rank, while explicit "
        "civilian/narrator matches are excluded. Check the linked transcript "
        "evidence against the video.</p>"
        "<p>Phrase and definition scores use transparent lexical/concept "
        "heuristics, not calibrated probabilities.</p>"
        f"{''.join(body)}</body></html>"
    )


def read_config_value(
    name: str,
    env_file: Path,
    environ: Mapping[str, str] | None = None,
) -> str:
    environment = os.environ if environ is None else environ
    environment_key = environment.get(name, "").strip()
    if environment_key:
        return environment_key
    if not env_file.exists():
        return ""
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise OSError(f"Cannot read environment file {env_file}: {exc}") from exc

    for line in lines:
        candidate = line.strip()
        if candidate.startswith("export "):
            candidate = candidate[len("export "):].strip()
        entry_name, separator, value = candidate.partition("=")
        if separator and entry_name.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            return value.strip()
    return ""


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rank exact phrase transcript matches and write an HTML review draft."
    )
    parser.add_argument("--header", type=Path, default=DEFAULT_HEADER)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument(
        "--local-transcripts",
        type=Path,
        default=DEFAULT_LOCAL_TRANSCRIPTS,
        help="Local transcript JSON directory (searched before RapidAPI).",
    )
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="Use local transcript JSON only; make no API requests.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=ROOT / ".env",
        help="File containing API keys (default: project .env).",
    )
    parser.add_argument(
        "--max-search-results",
        type=int,
        default=50,
        help="YouTube results per search page (maximum 50).",
    )
    parser.add_argument(
        "--max-fallback-searches",
        type=int,
        default=100,
        help="Maximum YouTube Data API search calls per run (default 100/day quota).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse the header and show candidate counts without network requests.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.max_search_results < 1 or args.max_search_results > 50:
        print("--max-search-results must be between 1 and 50.", file=sys.stderr)
        return 2
    if args.max_fallback_searches < 0:
        print("--max-fallback-searches cannot be negative.", file=sys.stderr)
        return 2
    try:
        items = find_phrase_items(args.header)
    except (OSError, ValueError) as exc:
        print(f"Cannot read phrase list: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"Parsed {len(items)} phrase entries from {args.header}")
        print(f"Existing numbered video links: {sum(len(item.candidates) for item in items)}")
        return 0

    if args.local_only and not args.local_transcripts.is_dir():
        print(
            f"Local transcript directory does not exist: {args.local_transcripts}",
            file=sys.stderr,
        )
        return 2
    try:
        search_api_key = (
            "" if args.local_only
            else read_config_value("YOUTUBE_API_KEY", args.env_file)
        )
        transcript_api_key = (
            None if args.local_only
            else read_config_value("YOUTUBE_TRANSCRIPTOR_KEY", args.env_file)
        )
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not args.local_only and not transcript_api_key:
        print(
            "YOUTUBE_TRANSCRIPTOR_KEY is missing from the environment and "
            f"{args.env_file}.",
            file=sys.stderr,
        )
        return 2
    if not args.local_only and not search_api_key:
        print(
            "YOUTUBE_API_KEY is missing from the environment and "
            f"{args.env_file}; configure it before starting so fallback "
            "search can run when needed.",
            file=sys.stderr,
        )
        return 2
    fetcher = RapidApiTranscriptFetcher(
        transcript_api_key,
        args.cache_dir,
        args.local_transcripts,
        local_only=args.local_only,
    )
    search = YoutubeSearch(search_api_key) if search_api_key else None
    try:
        run_analysis(
            items,
            fetcher,
            search,
            max_search_results=args.max_search_results,
            max_fallback_searches=args.max_fallback_searches,
        )
    except ExternalServiceError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report_html(items, args.header), encoding="utf-8")
    print(f"Wrote review report: {args.output}")
    if args.local_only:
        print("Offline mode: fallback YouTube searches were not run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
