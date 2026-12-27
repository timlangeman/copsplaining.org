from __future__ import annotations

import os
import unittest
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient
from pwdlib import PasswordHash

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
REPOSITORY_ROOT = BACKEND_DIR.parent

os.environ.update(
    {
        "APP_ENV": "production",
        "DATABASE_URL": "sqlite://",
        "SESSION_SECRET": "phrase-database-test-secret",
        "ADMIN_USERNAME": "test-admin",
        "ADMIN_PASSWORD_HASH": PasswordHash.recommended().hash("test-password"),
        "TRUST_PROXY_HEADERS": "true",
    }
)

from backend.app.database import Base, get_session  # noqa: E402
from backend.app.import_legacy import (  # noqa: E402
    merge_sources,
    parse_examples,
    parse_header_videos,
    phrase_match_key,
)
from backend.app.main import app  # noqa: E402
from backend.app.models import Category, Comment, Phrase, PhraseVideo, Video, PhraseVote  # noqa: E402

TEST_ENGINE = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSession = sessionmaker(bind=TEST_ENGINE, autoflush=False, expire_on_commit=False)


class LegacyImportTests(unittest.TestCase):
    def test_homepage_videos_override_catalog_videos_by_phrase(self) -> None:
        examples_path = REPOSITORY_ROOT / "examples.njk"
        header_path = REPOSITORY_ROOT / "_includes" / "header.njk"
        examples = parse_examples(examples_path)
        homepage_videos = parse_header_videos(header_path)
        merged = merge_sources(examples, header_path)

        self.assertEqual(len(examples), 128)
        self.assertEqual(len(homepage_videos), 28)
        for original, result in zip(examples, merged, strict=True):
            key = phrase_match_key(original.phrase)
            expected = homepage_videos[key] if key in homepage_videos else original.videos
            self.assertEqual(result.videos, expected, original.phrase)

    def test_confirmed_phrase_variants_share_a_match_key(self) -> None:
        aliases = (
            ("This is just procedure.", "This is just standard procedure."),
            (
                "I smell an odor of marijuana / alcohol.",
                "I smell an odor of marijuana.",
            ),
            (
                "We can do this the easy way or the hard way. (Police Imitation)",
                "We can do this the easy way or the hard way.",
            ),
        )
        for homepage_phrase, catalog_phrase in aliases:
            with self.subTest(homepage_phrase=homepage_phrase):
                self.assertEqual(
                    phrase_match_key(homepage_phrase),
                    phrase_match_key(catalog_phrase),
                )


class PhraseDatabaseApiTests(unittest.TestCase):
    def setUp(self) -> None:
        Base.metadata.create_all(TEST_ENGINE)
        with TestSession() as session:
            category = Category(category="Test category")
            session.add(category)
            session.flush()
            phrase = Phrase(
                category_id=category.id,
                phrase="Test phrase",
                translation="Translation",
                subtext="Subtext",
                impact="Impact",
                long_term_trust="Long-term trust",
                counter_response="Counter-response",
                status="approved",
                source_order=0,
            )
            video = Video(
                youtube_video_id="abcDEF12345",
                url="https://www.youtube.com/watch?v=abcDEF12345",
                title="Test video",
                status="approved",
                comments_imported=True,
            )
            session.add_all([phrase, video])
            session.flush()
            session.add(
                PhraseVideo(
                    phrase_id=phrase.id,
                    video_id=video.id,
                    url=video.url,
                    source_order=0,
                    status="approved",
                )
            )
            self.phrase_id = phrase.id
            self.video_id = video.id
            session.commit()

        def override_session():
            with TestSession() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        self.client = TestClient(
            app,
            base_url="https://testserver",
            headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        app.dependency_overrides.clear()
        Base.metadata.drop_all(TEST_ENGINE)

    def test_votes_update_hide_globally_and_can_be_undone(self) -> None:
        first_vote = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": 1},
        )
        self.assertEqual(first_vote.status_code, 200)

        second_client = TestClient(
            app,
            base_url="https://testserver",
            headers={"X-Forwarded-For": "203.0.113.11"},
        )
        second_vote = second_client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": 1},
        )
        self.assertEqual(second_vote.json()["vote_total"], 2)

        changed_vote = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": -1},
        )
        self.assertEqual(changed_vote.json()["vote_total"], 0)
        with TestSession() as session:
            vote_count = session.scalar(
                select(func.count()).select_from(PhraseVote).where(
                    PhraseVote.phrase_id == self.phrase_id
                )
            )
        self.assertEqual(vote_count, 2)

        hidden_vote = second_client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": -1},
        )
        self.assertTrue(hidden_vote.json()["hidden"])
        hidden_catalog = second_client.get("/api/v1/phrases").json()
        self.assertEqual(hidden_catalog["categories"][0]["phrases"], [])

        second_undo = second_client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}/undo",
        )
        self.assertEqual(second_undo.status_code, 200)
        first_undo = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}/undo",
        )
        self.assertEqual(first_undo.status_code, 200)
        visible_catalog = self.client.get("/api/v1/phrases").json()
        self.assertEqual(len(visible_catalog["categories"][0]["phrases"]), 1)

    def test_submissions_remain_pending_until_admin_approves_them(self) -> None:
        response = self.client.post(
            "/api/v1/submissions/phrases",
            json={
                "category_id": 1,
                "phrase": "A suggested phrase",
                "translation": "A translation",
                "subtext": "A subtext",
                "impact": "An impact",
                "long_term_trust": "A long-term effect",
                "counter_response": "A response",
            },
        )
        self.assertEqual(response.status_code, 202)
        phrase_id = response.json()["id"]
        catalog = self.client.get("/api/v1/phrases").json()
        self.assertEqual(len(catalog["categories"][0]["phrases"]), 1)

        csrf = self.client.get("/api/v1/admin/session").json()["csrf_token"]
        login = self.client.post(
            "/api/v1/admin/login",
            headers={"X-CSRF-Token": csrf},
            json={"username": "test-admin", "password": "test-password"},
        )
        self.assertEqual(login.status_code, 200)
        review = self.client.post(
            f"/api/v1/admin/review/phrase/{phrase_id}",
            headers={"X-CSRF-Token": login.json()["csrf_token"]},
            json={"action": "approve"},
        )
        self.assertEqual(review.status_code, 200)
        approved_catalog = self.client.get("/api/v1/phrases").json()
        self.assertEqual(len(approved_catalog["categories"][0]["phrases"]), 2)

    def test_comments_are_paginated_in_source_order(self) -> None:
        with TestSession() as session:
            session.add_all(
                Comment(
                    video_id=self.video_id,
                    youtube_comment_id=f"comment-{index}",
                    author_name="Commenter",
                    text=f"Comment {index}",
                    source_order=index,
                    origin="youtube",
                    status="approved",
                )
                for index in range(51)
            )
            session.commit()

        first_page = self.client.get(
            f"/api/v1/videos/{self.video_id}/comments?limit=50"
        ).json()
        self.assertEqual(len(first_page["comments"]), 50)
        self.assertTrue(first_page["has_more"])
        self.assertEqual(first_page["next_offset"], 50)
        second_page = self.client.get(
            f"/api/v1/videos/{self.video_id}/comments?offset=50&limit=50"
        ).json()
        self.assertEqual([item["text"] for item in second_page["comments"]], ["Comment 50"])
        self.assertFalse(second_page["has_more"])


if __name__ == "__main__":
    unittest.main()
