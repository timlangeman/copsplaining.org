from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from scripts.rank_phrase_videos import (
    PhraseItem,
    RapidApiTranscriptFetcher,
    TranscriptSegment,
    TranscriptUnavailable,
    VideoCandidate,
    YoutubeSearch,
    analyze_candidate,
    find_exact_occurrences,
    find_phrase_items,
    match_evidence,
    parse_youtube_time,
    read_config_value,
    report_html,
    run_analysis,
    timestamp_url,
    youtube_timestamp_seconds,
    youtube_video_id,
)


class PhraseVideoScriptTests(unittest.TestCase):
    def test_extracts_phrase_definitions_and_numbered_links(self) -> None:
        markup = """
        <ol id="phrases">
          <li>
            <div class="title">
              <a class="video_icon" href="https://youtu.be/icon?t=20">icon</a>
              <span class="title"><strong>“I’m not going to play that game”</strong></span>
              <div class="video_list">
                <a class="video" href="https://youtu.be/abc123?t=40"
                   title="Channel: Video">1</a> |
                <a href="https://youtu.be/ignore?t=3">not a number</a>
              </div>
            </div>
            <span class="translation">I refuse to acknowledge your rights.</span>
            <span class="subtext">Dismisses a legal objection.</span>
            <span class="long-term-damage">Reduces trust.</span>
          </li>
        </ol>
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            header = Path(temp_dir) / "header.njk"
            header.write_text(markup, encoding="utf-8")
            items = find_phrase_items(header)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].phrase, "I’m not going to play that game")
        self.assertEqual(items[0].translation, "I refuse to acknowledge your rights.")
        self.assertEqual(len(items[0].candidates), 1)
        self.assertEqual(items[0].candidates[0].video_id, "abc123")

    def test_exact_phrase_can_span_caption_segments_and_normalizes_punctuation(self) -> None:
        segments = [
            TranscriptSegment("I'm not going to", 10.0, 1.0),
            TranscriptSegment("play that game.", 12.0, 1.0),
        ]
        self.assertEqual(
            find_exact_occurrences("I’m not going to play that game", segments),
            [(0, 10.0)],
        )

    def test_phrase_title_alternatives_match_and_rank_individually(self) -> None:
        phrase = PhraseItem(
            index=1,
            phrase="Relax”, “Calm down”, “You don’t have to shout",
            translation="Dismisses rights and refuses to explain.",
            subtext="",
            long_term_damage="",
            icon_url="",
            candidates=[],
            phrase_options=["Relax", "Calm down", "You don’t have to shout"],
        )

        class FakeFetcher:
            def fetch(self, video_id: str) -> list[TranscriptSegment]:
                return [
                    TranscriptSegment(
                        "Officer: Calm down. I dismiss your rights and refuse "
                        "to explain the legal basis.",
                        20,
                        5,
                    )
                ]

        result = analyze_candidate(
            phrase,
            VideoCandidate(
                video_id="video-1",
                url="https://youtu.be/video-1",
                title="Test video",
            ),
            FakeFetcher(),
        )

        self.assertEqual(result.status, "qualified")
        self.assertIsNotNone(result.evidence)
        self.assertEqual(result.evidence.matched_phrase, "Calm down")

    def test_context_definition_score_excludes_phrase_only_overlap(self) -> None:
        segments = [
            TranscriptSegment(
                "Officer: I’m not going to play that game. Give me your ID. "
                "Your rights do not matter. You are under arrest, and I do not "
                "have to explain why.",
                100.0,
                12.0,
            )
        ]
        evidence = match_evidence(
            "I’m not going to play that game",
            "Dismisses legal rights, refuses to explain, and demands compliance.",
            segments,
            (0, 100.0),
        )
        self.assertEqual(evidence.speaker_status, "likely_police")
        self.assertIn("rights_and_law", evidence.matched_concepts)
        self.assertIn("explanation", evidence.matched_concepts)

    def test_explicit_narrator_match_is_not_qualified_as_police_dialogue(self) -> None:
        segments = [
            TranscriptSegment(
                "Narrator: I don't want to argue. The officer is still talking.",
                30,
                5,
            )
        ]
        evidence = match_evidence(
            "I don't want to argue",
            "Dismisses legal rights and refuses to explain.",
            segments,
            (0, 30),
        )
        self.assertEqual(evidence.speaker_status, "not_police")
        self.assertFalse(evidence.qualifies)

    def test_semantic_matches_and_uncertain_speakers_are_ranked(self) -> None:
        phrase = PhraseItem(
            index=1,
            phrase="I don’t want to argue",
            translation="Dismisses legal rights and refuses to explain.",
            subtext="",
            long_term_damage="",
            icon_url="",
            candidates=[],
        )

        class FakeFetcher:
            def fetch(self, video_id: str) -> list[TranscriptSegment]:
                prefix = "Officer: " if video_id == "likely-police" else ""
                return [
                    TranscriptSegment(
                        prefix
                        + "I will not debate your legal rights, and I refuse "
                        + "to explain the basis.",
                        20,
                        5,
                    )
                ]

        likely_police = analyze_candidate(
            phrase,
            VideoCandidate(
                video_id="likely-police",
                url="https://youtu.be/likely-police",
                source_rank=1,
            ),
            FakeFetcher(),
        )
        uncertain = analyze_candidate(
            phrase,
            VideoCandidate(
                video_id="uncertain",
                url="https://youtu.be/uncertain",
                source_rank=0,
            ),
            FakeFetcher(),
        )

        self.assertEqual(likely_police.status, "qualified")
        self.assertFalse(likely_police.evidence.exact_match)
        self.assertEqual(uncertain.status, "ranked_match")
        phrase.results = [uncertain, likely_police]
        self.assertEqual(
            [result.candidate.video_id for result in phrase.ranked_results],
            ["likely-police", "uncertain"],
        )

    def test_youtube_time_and_video_id_parsing(self) -> None:
        self.assertEqual(parse_youtube_time("1h2m3s"), 3723)
        self.assertEqual(parse_youtube_time("72"), 72)
        self.assertEqual(
            youtube_video_id("https://www.youtube.com/watch?v=abc123&t=45"),
            "abc123",
        )
        self.assertEqual(
            youtube_timestamp_seconds("https://youtu.be/abc123?t=1m12s"),
            72,
        )
        self.assertIsNone(youtube_timestamp_seconds("https://youtu.be/abc123"))
        self.assertEqual(timestamp_url("abc123", 44.9), "https://youtu.be/abc123?t=44")

    def test_candidate_timestamp_anchors_transcript_relevance(self) -> None:
        phrase = PhraseItem(
            index=1,
            phrase="Stop resisting",
            translation="An officer uses force or commands compliance.",
            subtext="",
            long_term_damage="",
            icon_url="",
            candidates=[],
        )

        class FakeFetcher:
            def fetch(self, video_id: str) -> list[TranscriptSegment]:
                return [
                    TranscriptSegment(
                        "Officer: Stop resisting. Put your hands behind your back.",
                        10,
                        5,
                    ),
                    TranscriptSegment(
                        "We are discussing a routine appointment today.",
                        98,
                        5,
                    ),
                ]

        result = analyze_candidate(
            phrase,
            VideoCandidate(
                video_id="video-1",
                url="https://youtu.be/video-1?t=100",
                timestamp_seconds=100,
            ),
            FakeFetcher(),
        )

        self.assertEqual(result.status, "low_relevance")
        self.assertFalse(result.evidence.exact_match)
        self.assertEqual(result.evidence.start_seconds, 98)

    def test_api_key_loads_from_env_file_and_environment_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_file = Path(temp_dir) / ".env"
            env_file.write_text(
                "YOUTUBE_TRANSCRIPTOR_KEY=unrelated\n"
                "YOUTUBE_API_KEY='google-key-from-file'\n",
                encoding="utf-8",
            )
            self.assertEqual(
                read_config_value("YOUTUBE_API_KEY", env_file, {}),
                "google-key-from-file",
            )
            self.assertEqual(
                read_config_value(
                    "YOUTUBE_API_KEY",
                    env_file,
                    {"YOUTUBE_API_KEY": "google-key-from-env"},
                ),
                "google-key-from-env",
            )
            self.assertEqual(
                read_config_value("YOUTUBE_TRANSCRIPTOR_KEY", env_file, {}),
                "unrelated",
            )

    def test_transcriptor_response_requires_timestamped_segments(self) -> None:
        segments = RapidApiTranscriptFetcher._parse_response([
            {
                "transcription": [
                    {"subtitle": "First caption", "start": 0, "duration": 1.2},
                    {"text": "Second caption", "start": 1.2, "duration": 1},
                ]
            }
        ])
        self.assertEqual(
            segments,
            [
                TranscriptSegment("First caption", 0.0, 1.2),
                TranscriptSegment("Second caption", 1.2, 1.0),
            ],
        )

    def test_local_transcripts_are_used_offline_and_html_entities_are_decoded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            local_dir = Path(temp_dir) / "transcripts"
            channel_dir = local_dir / "Channel"
            channel_dir.mkdir(parents=True)
            (channel_dir / "video-1.json").write_text(
                '{"transcription":[{"subtitle":"I don&#39;t want to argue",'
                '"start":0,"dur":2}]}',
                encoding="utf-8",
            )
            fetcher = RapidApiTranscriptFetcher(
                None,
                Path(temp_dir) / "cache",
                local_dir,
                local_only=True,
            )

            segments = fetcher.fetch("video-1")

            self.assertEqual(
                segments,
                [TranscriptSegment("I don't want to argue", 0.0, 2.0)],
            )
            with self.assertRaises(TranscriptUnavailable):
                fetcher.fetch("missing-video")

    def test_fallback_search_paginates_until_five_qualifying_videos(self) -> None:
        phrase = PhraseItem(
            index=1,
            phrase="I don't want to argue",
            translation="The officer dismisses rights and refuses to explain.",
            subtext="",
            long_term_damage="",
            icon_url="",
            candidates=[],
        )

        class FakeFetcher:
            def fetch(self, video_id: str) -> list[TranscriptSegment]:
                return [
                    TranscriptSegment(
                        "Officer: I don't want to argue. I don't have to explain "
                        "your rights.",
                        20,
                        4,
                    )
                ]

        class FakeSearch:
            calls = 0

            def search(self, phrase, max_results, page_token=None):
                self.calls += 1
                first_id = 1 if page_token is None else 3
                candidates = [
                    VideoCandidate(
                        video_id=f"video-{number}",
                        url=f"https://youtu.be/video-{number}",
                        title=f"Channel: Video {number}",
                        source="youtube_search",
                        source_rank=number - first_id,
                    )
                    for number in range(first_id, first_id + (2 if page_token is None else 3))
                ]
                return candidates, "next-page" if page_token is None else None

        search = FakeSearch()
        run_analysis(phrase_items := [phrase], FakeFetcher(), search, 50, 10)

        self.assertEqual(search.calls, 2)
        self.assertEqual(
            [result.candidate.video_id for result in phrase.qualified_results],
            [f"video-{number}" for number in range(1, 6)],
        )
        report = report_html(phrase_items, Path("header.njk"))
        self.assertIn(">5</a>", report)
        self.assertIn('href="https://youtu.be/video-1?t=20"', report)

    def test_fallback_search_query_includes_each_title_alternative(self) -> None:
        phrase = PhraseItem(
            index=1,
            phrase="Relax”, “Calm down”, “You don’t have to shout",
            translation="Dismisses the other person’s concern.",
            subtext="",
            long_term_damage="",
            icon_url="",
            candidates=[],
            phrase_options=["Relax", "Calm down", "You don’t have to shout"],
        )
        with patch(
            "scripts.rank_phrase_videos.urlopen",
            return_value=BytesIO(b'{"items": []}'),
        ) as open_url:
            YoutubeSearch("test-key").search(phrase, 10)

        request_url = open_url.call_args.args[0]
        query = parse_qs(urlparse(request_url).query)["q"][0]
        self.assertIn('"Relax" | "Calm down" | "You don’t have to shout"', query)

    def test_workspace_header_extracts_all_phrase_items(self) -> None:
        header_path = Path(__file__).resolve().parents[1] / "_includes" / "header.njk"
        items = find_phrase_items(header_path)
        self.assertEqual(len(items), 28)
        self.assertTrue(all(item.phrase and item.translation for item in items))
        multi_phrase = next(item for item in items if item.phrase.startswith("Relax"))
        self.assertEqual(
            multi_phrase.exact_phrases,
            ["Relax", "Calm down", "You don’t have to shout"],
        )
        stop_resisting = next(item for item in items if item.phrase == "Stop resisting")
        self.assertEqual(len(stop_resisting.candidates), 10)
        self.assertEqual(
            stop_resisting.candidates[0].video_id,
            "DHEvHKN5BlI",
        )


if __name__ == "__main__":
    unittest.main()
