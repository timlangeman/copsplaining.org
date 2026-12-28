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
from backend.app.models import (  # noqa: E402
    AuthToken,
    Category,
    Comment,
    LoginEvent,
    Phrase,
    PhraseVideo,
    PhraseVote,
    User,
    Video,
)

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
        Base.metadata.drop_all(TEST_ENGINE)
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
            voter = User(
                email="voter@example.com",
                password_hash=PasswordHash.recommended().hash("long-test-password"),
                email_verified=True,
            )
            second_voter = User(
                email="second@example.com",
                password_hash=PasswordHash.recommended().hash("long-test-password"),
                email_verified=True,
            )
            session.add_all([phrase, video, voter, second_voter])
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
            self.voter_id = voter.id
            self.second_voter_id = second_voter.id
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
        csrf = self.client.get("/api/v1/auth/session").json()["csrf_token"]
        login = self.client.post(
            "/api/v1/auth/login",
            headers={"X-CSRF-Token": csrf},
            json={"email": "voter@example.com", "password": "long-test-password"},
        )
        self.assertEqual(login.status_code, 200)
        self.csrf_token = login.json()["csrf_token"]

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        app.dependency_overrides.clear()
        Base.metadata.drop_all(TEST_ENGINE)

    def test_votes_update_hide_globally_and_can_be_undone(self) -> None:
        first_vote = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            headers={"X-CSRF-Token": self.csrf_token},
            json={"vote": 1},
        )
        self.assertEqual(first_vote.status_code, 200)

        second_client = TestClient(
            app,
            base_url="https://testserver",
            headers={"X-Forwarded-For": "203.0.113.11"},
        )
        second_csrf = second_client.get("/api/v1/auth/session").json()["csrf_token"]
        second_login = second_client.post(
            "/api/v1/auth/login",
            headers={"X-CSRF-Token": second_csrf},
            json={"email": "second@example.com", "password": "long-test-password"},
        )
        self.assertEqual(second_login.status_code, 200)
        second_csrf = second_login.json()["csrf_token"]
        second_vote = second_client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            headers={"X-CSRF-Token": second_csrf},
            json={"vote": 1},
        )
        self.assertEqual(second_vote.json()["vote_total"], 2)

        changed_vote = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            headers={"X-CSRF-Token": self.csrf_token},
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
            headers={"X-CSRF-Token": second_csrf},
            json={"vote": -1},
        )
        self.assertTrue(hidden_vote.json()["hidden"])
        hidden_catalog = second_client.get("/api/v1/phrases").json()
        self.assertEqual(hidden_catalog["categories"][0]["phrases"], [])

        second_undo = second_client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}/undo",
            headers={"X-CSRF-Token": second_csrf},
        )
        self.assertEqual(second_undo.status_code, 200)
        first_undo = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}/undo",
            headers={"X-CSRF-Token": self.csrf_token},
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

    def test_registration_verification_and_password_reset_use_single_use_tokens(self) -> None:
        import backend.app.auth as auth
        from unittest.mock import patch

        guest = TestClient(
            app,
            base_url="https://testserver",
            headers={"X-Forwarded-For": "203.0.113.12"},
        )
        csrf = guest.get("/api/v1/auth/session").json()["csrf_token"]
        with (
            patch.object(auth, "_mail_configured", return_value=True),
            patch.object(auth, "_send_action_link") as send_link,
        ):
            registered = guest.post(
                "/api/v1/auth/register",
                headers={"X-CSRF-Token": csrf},
                json={"email": "new-user@example.com", "password": "a-very-long-password"},
            )
            self.assertEqual(registered.status_code, 202)
            verify_token = send_link.call_args.args[2]
            with TestSession() as session:
                token_row = session.scalar(
                    select(AuthToken).where(AuthToken.purpose == "verify_email")
                )
                self.assertNotEqual(token_row.token_hash, verify_token)
                self.assertFalse(session.scalar(
                    select(User).where(User.email == "new-user@example.com")
                ).email_verified)

            verified = guest.post(
                "/api/v1/auth/verify-email",
                json={"token": verify_token},
            )
            self.assertEqual(verified.status_code, 200)
            replay = guest.post("/api/v1/auth/verify-email", json={"token": verify_token})
            self.assertEqual(replay.status_code, 400)

            csrf = guest.get("/api/v1/auth/session").json()["csrf_token"]
            reset_requested = guest.post(
                "/api/v1/auth/password-reset/request",
                headers={"X-CSRF-Token": csrf},
                json={"email": "new-user@example.com"},
            )
            self.assertEqual(reset_requested.status_code, 202)
            reset_token = send_link.call_args.args[2]
            csrf = guest.get("/api/v1/auth/session").json()["csrf_token"]
            changed = guest.post(
                "/api/v1/auth/password-reset/complete",
                headers={"X-CSRF-Token": csrf},
                json={"token": reset_token, "password": "another-very-long-password"},
            )
            self.assertEqual(changed.status_code, 200)
            csrf = guest.get("/api/v1/auth/session").json()["csrf_token"]
            login = guest.post(
                "/api/v1/auth/login",
                headers={"X-CSRF-Token": csrf},
                json={"email": "new-user@example.com", "password": "another-very-long-password"},
            )
            self.assertEqual(login.status_code, 200)

    def test_account_deletion_keeps_vote_totals_but_anonymizes_votes(self) -> None:
        cast = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            headers={"X-CSRF-Token": self.csrf_token},
            json={"vote": 1},
        )
        self.assertEqual(cast.status_code, 200)
        deleted = self.client.request(
            "DELETE",
            "/api/v1/auth/account",
            headers={"X-CSRF-Token": self.csrf_token},
            json={"password": "long-test-password"},
        )
        self.assertEqual(deleted.status_code, 200)
        with TestSession() as session:
            vote = session.scalar(select(PhraseVote).where(PhraseVote.phrase_id == self.phrase_id))
            self.assertIsNone(vote.user_id)
            self.assertIsNone(session.get(User, self.voter_id))
            self.assertEqual(session.scalar(select(func.sum(PhraseVote.vote))), 1)

    def test_votes_require_a_verified_account_and_csrf_token(self) -> None:
        guest = TestClient(
            app,
            base_url="https://testserver",
            headers={"X-Forwarded-For": "203.0.113.13"},
        )
        response = guest.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": 1},
        )
        self.assertEqual(response.status_code, 401)
        missing_csrf = self.client.post(
            f"/api/v1/votes/phrase/{self.phrase_id}",
            json={"vote": 1},
        )
        self.assertEqual(missing_csrf.status_code, 403)


if __name__ == "__main__":
    unittest.main()
