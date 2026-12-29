from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Category, Phrase, PhraseVideo, Video
from .youtube import parse_video_url

CATEGORY_NAMES = (
    "Blame Shifting & Gaslighting",
    "Pretext & Casual Interrogation",
    "Search Justifications",
    "ID Requests & Personal Info Fishing",
    "Detention / Arrest",
    "Narrative Control & Deflection",
    "Control and Compliance",
)
CATEGORY_LETTERS = dict(zip("ABCDEFG", CATEGORY_NAMES, strict=True))
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PHRASE_MATCH_ALIASES = {
    "this is just procedure": "this is just standard procedure",
    "i smell an odor of marijuana / alcohol": "i smell an odor of marijuana",
    "i smell an odor of marijuana / i smellan odor of alcohol": (
        "i smell an odor of marijuana"
    ),
    "we can do this the easy way or the hard way. (police imitation": (
        "we can do this the easy way or the hard way"
    ),
    "we can do this the easy way or the hard way. (police imitation)": (
        "we can do this the easy way or the hard way"
    ),
    "we can do this the easy way or the hard way (police imitation": (
        "we can do this the easy way or the hard way"
    ),
    "when i'm telling you to have a seat, then you're going to listen (new": (
        "when i'm telling you to have a seat, then you're going to listen (new"
    ),
    "when i'm telling you to have a seat, then you're going to listen. (new": (
        "when i'm telling you to have a seat, then you're going to listen (new"
    ),
}


@dataclass(frozen=True)
class LegacyVideo:
    youtube_video_id: str
    url: str
    title: str
    source_order: int


@dataclass(frozen=True)
class LegacyPhrase:
    category: str
    phrase: str
    translation: str
    subtext: str
    impact: str
    long_term_trust: str
    counter_response: str
    source_order: int
    videos: tuple[LegacyVideo, ...]


def _clean_text(value: str) -> str:
    value = value.replace("\xa0", " ").replace("\u200b", "")
    return re.sub(r"\s+", " ", value).strip()


def _owned_nodes(item: Tag, selector: str) -> list[Tag]:
    return [
        node
        for node in item.select(selector)
        if node.find_parent("li") is item
    ]


def normalize_phrase(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = value.translate(
        str.maketrans(
            {
                "\u2018": "'",
                "\u2019": "'",
                "\u201c": '"',
                "\u201d": '"',
                "\u02bc": "'",
            }
        )
    )
    value = re.sub(r"^[^\w]+|[^\w]+$", "", value)
    return re.sub(r"\s+", " ", value)


def phrase_match_key(value: str) -> str:
    key = normalize_phrase(value).replace('"', "")
    return PHRASE_MATCH_ALIASES.get(key, key)


def _phrase_text(item: Tag) -> str:
    titles = _owned_nodes(item, "div.title")
    title = titles[0] if titles else None
    if title is None:
        raise ValueError("A legacy phrase is missing its title element.")

    term = title.select_one("strong.term")
    if term is not None:
        term_text = _clean_text(term.get_text(" ", strip=True)).strip("“”\"' ")
        if normalize_phrase(term_text):
            return term_text

    for anchor in title.select("a[href]"):
        classes = anchor.get("class", [])
        if "video_icon" in classes or anchor.find_parent(class_="video_list"):
            continue
        anchor_text = _clean_text(anchor.get_text(" ", strip=True)).strip("“”\"' ")
        if normalize_phrase(anchor_text):
            return anchor_text

    clone = BeautifulSoup(str(title), "html.parser")
    for node in clone.select(".video_icon, .video_list, a.anchor"):
        node.decompose()
    phrase = _clean_text(clone.get_text(" ", strip=True))
    phrase = re.sub(r"\(\s*\)", "", phrase)
    phrase = re.sub(r"\s*[|]\s*$", "", phrase).strip("“”\"' ")
    if not normalize_phrase(phrase):
        raise ValueError("A legacy phrase has no readable title text.")
    return phrase


def _video_links(item: Tag) -> tuple[LegacyVideo, ...]:
    titles = _owned_nodes(item, "div.title")
    title = titles[0] if titles else None
    if title is None:
        return ()

    anchors: list[tuple[int, Tag]] = []
    for icon in _owned_nodes(item, "div.title a.video_icon[href]"):
        anchors.append((0, icon))
    for anchor in _owned_nodes(item, ".video_list a[href]"):
        label = _clean_text(anchor.get_text(" ", strip=True))
        rank = int(label) if label.isdigit() else 1_000_000 + len(anchors)
        anchors.append((rank, anchor))
    for anchor in _owned_nodes(item, "div.title a.video[href]"):
        if "video_icon" in anchor.get("class", []) or anchor.find_parent(class_="video_list"):
            continue
        anchors.append((len(anchors), anchor))

    found: dict[str, LegacyVideo] = {}
    for source_order, anchor in anchors:
        url = str(anchor.get("href", "")).strip()
        try:
            youtube_id, canonical_url = parse_video_url(url)
        except ValueError:
            continue
        title_text = _clean_text(str(anchor.get("title", ""))) or youtube_id
        existing = found.get(youtube_id)
        candidate = LegacyVideo(
            youtube_video_id=youtube_id,
            url=url or canonical_url,
            title=title_text,
            source_order=source_order,
        )
        if existing is None:
            found[youtube_id] = candidate
        else:
            found[youtube_id] = LegacyVideo(
                youtube_video_id=youtube_id,
                url=existing.url,
                title=existing.title if existing.title != youtube_id else title_text,
                source_order=min(existing.source_order, source_order),
            )

    ordered = sorted(found.values(), key=lambda video: (video.source_order, video.youtube_video_id))
    return tuple(
        LegacyVideo(video.youtube_video_id, video.url, video.title, order)
        for order, video in enumerate(ordered)
    )


def _field_text(item: Tag, class_name: str) -> str:
    nodes = _owned_nodes(item, f".{class_name}")
    node = nodes[0] if nodes else None
    return _clean_text(node.get_text(" ", strip=True)) if node else ""


def _category_sections(soup: BeautifulSoup) -> list[tuple[str, list[Tag]]]:
    sections: list[tuple[str, list[Tag]]] = []
    heading_pattern = re.compile(
        r"^\s*([A-G])\.\s*(.*?)\s*[:.]\s*\d+\s+phrases?\b",
        re.IGNORECASE,
    )
    for heading in soup.find_all("h3"):
        match = heading_pattern.search(heading.get_text(" ", strip=True))
        if match is None:
            continue
        letter = match.group(1).upper()
        expected_name = CATEGORY_LETTERS[letter]
        actual_name = match.group(2).strip(" .:’'\"“”")
        if normalize_phrase(actual_name) != normalize_phrase(expected_name):
            raise ValueError(
                f"Unexpected category heading {actual_name!r}; expected {expected_name!r}."
            )
        listing = heading.find_next("ol")
        if listing is None:
            raise ValueError(f"Category {expected_name!r} has no phrase list.")
        items = listing.find_all("li", recursive=False)
        sections.append((expected_name, items))
    if tuple(name for name, _ in sections) != CATEGORY_NAMES:
        raise ValueError("The legacy page must contain all seven category sections in order.")
    return sections


def parse_examples(path: Path) -> list[LegacyPhrase]:
    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    phrases: list[LegacyPhrase] = []
    for category, entries in _category_sections(soup):
        for order, item in enumerate(entries):
            phrase = _phrase_text(item)
            fields = {
                "translation": _field_text(item, "translation"),
                "subtext": _field_text(item, "subtext"),
                "impact": _field_text(item, "impact"),
                "long_term_trust": _field_text(item, "long-term-damage"),
                "counter_response": _field_text(item, "counter-response"),
            }
            missing = [name for name, value in fields.items() if not value]
            if missing:
                raise ValueError(
                    f"Phrase {phrase!r} is missing required fields: {', '.join(missing)}."
                )
            phrases.append(
                LegacyPhrase(
                    category=category,
                    phrase=phrase,
                    source_order=order,
                    videos=_video_links(item),
                    **fields,
                )
            )
    return phrases


def parse_header_videos(path: Path) -> dict[str, tuple[LegacyVideo, ...]]:
    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    phrase_list = soup.select_one("ol#phrases")
    if phrase_list is None:
        raise ValueError("The homepage has no ol#phrases list.")

    videos_by_phrase: dict[str, tuple[LegacyVideo, ...]] = {}
    for item in phrase_list.find_all("li"):
        phrase = _phrase_text(item)
        key = phrase_match_key(phrase)
        if not key:
            raise ValueError("A homepage phrase could not be normalized.")
        if key in videos_by_phrase:
            raise ValueError(f"Homepage phrase text is duplicated: {phrase!r}.")
        videos_by_phrase[key] = _video_links(item)
    return videos_by_phrase


def merge_sources(examples: list[LegacyPhrase], header_path: Path) -> list[LegacyPhrase]:
    homepage_videos = parse_header_videos(header_path)
    merged: list[LegacyPhrase] = []
    for example in examples:
        key = phrase_match_key(example.phrase)
        videos = homepage_videos[key] if key in homepage_videos else example.videos
        merged.append(
            LegacyPhrase(
                category=example.category,
                phrase=example.phrase,
                translation=example.translation,
                subtext=example.subtext,
                impact=example.impact,
                long_term_trust=example.long_term_trust,
                counter_response=example.counter_response,
                source_order=example.source_order,
                videos=videos,
            )
        )
    unmatched = set(homepage_videos) - {phrase_match_key(item.phrase) for item in examples}
    if unmatched:
        examples_by_key = {normalize_phrase(item.phrase): item.phrase for item in examples}
        raise ValueError(
            "Homepage phrases missing from examples.njk: "
            + ", ".join(sorted(examples_by_key.get(key, key) for key in unmatched))
        )
    return merged


def _source_key(category: str, phrase: str, order: int) -> str:
    value = f"{category}\0{normalize_phrase(phrase)}\0{order}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def import_legacy_content(
    session: Session,
    phrases: list[LegacyPhrase],
) -> dict[str, int]:
    category_rows: dict[str, Category] = {}
    for name in CATEGORY_NAMES:
        category = session.scalar(select(Category).where(Category.category == name))
        if category is None:
            category = Category(category=name)
            session.add(category)
            session.flush()
        category_rows[name] = category

    imported_video_count = 0
    for legacy in phrases:
        category = category_rows[legacy.category]
        key = _source_key(legacy.category, legacy.phrase, legacy.source_order)
        phrase = session.scalar(select(Phrase).where(Phrase.source_key == key))
        if phrase is None:
            phrase = Phrase(
                category_id=category.id,
                phrase=legacy.phrase,
                source_key=key,
                status="approved",
                source_order=legacy.source_order,
            )
            session.add(phrase)
            session.flush()
        phrase.category_id = category.id
        phrase.phrase = legacy.phrase
        phrase.translation = legacy.translation
        phrase.subtext = legacy.subtext
        phrase.impact = legacy.impact
        phrase.long_term_trust = legacy.long_term_trust
        phrase.counter_response = legacy.counter_response
        phrase.status = "approved"
        phrase.source_order = legacy.source_order
        session.flush()

        for legacy_video in legacy.videos:
            video = session.scalar(
                select(Video).where(Video.youtube_video_id == legacy_video.youtube_video_id)
            )
            if video is None:
                video = Video(
                    youtube_video_id=legacy_video.youtube_video_id,
                    url=legacy_video.url,
                    title=legacy_video.title,
                    status="approved",
                )
                session.add(video)
                imported_video_count += 1
            else:
                video.url = legacy_video.url
                video.title = legacy_video.title
                video.status = "approved"
            session.flush()

            video_link = session.scalar(
                select(PhraseVideo).where(
                    PhraseVideo.phrase_id == phrase.id,
                    PhraseVideo.video_id == video.id,
                )
            )
            if video_link is None:
                video_link = PhraseVideo(
                    phrase_id=phrase.id,
                    video_id=video.id,
                    url=legacy_video.url,
                    source_order=legacy_video.source_order,
                    status="approved",
                )
                session.add(video_link)
            else:
                video_link.url = legacy_video.url
                video_link.source_order = legacy_video.source_order
                video_link.status = "approved"

    session.commit()
    return {
        "categories": len(category_rows),
        "phrases": len(phrases),
        "videos_added": imported_video_count,
    }


def load_legacy_content(
    session: Session,
    examples_path: Path | None = None,
    header_path: Path | None = None,
) -> dict[str, int]:
    examples_path = examples_path or REPOSITORY_ROOT / "examples.njk"
    header_path = header_path or REPOSITORY_ROOT / "_includes" / "header.njk"
    parsed = parse_examples(examples_path)
    merged = merge_sources(parsed, header_path)
    return import_legacy_content(session, merged)

