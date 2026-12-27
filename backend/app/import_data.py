from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .database import SessionLocal
from .import_legacy import REPOSITORY_ROOT, load_legacy_content, merge_sources, parse_examples
from .models import Comment, Video
from .youtube import YouTubeCommentData, fetch_top_level_comments


def _published_at(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _store_comments(session: Session, video: Video, items: list[YouTubeCommentData]) -> int:
    count = 0
    for item in items:
        session.add(
            Comment(
                video_id=video.id,
                youtube_comment_id=item.comment_id,
                author_name=item.author_name,
                text=item.text,
                youtube_like_count=item.like_count,
                source_order=item.source_order,
                origin="youtube",
                status="approved",
                published_at=_published_at(item.published_at),
            )
        )
        count += 1
    video.comments_imported = True
    session.commit()
    return count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import the existing phrase/video catalog and optionally fetch YouTube comments."
    )
    parser.add_argument(
        "--examples",
        type=Path,
        default=REPOSITORY_ROOT / "examples.njk",
        help="Path to the examples.njk catalog.",
    )
    parser.add_argument(
        "--header",
        type=Path,
        default=REPOSITORY_ROOT / "_includes" / "header.njk",
        help="Path to the homepage header.njk file.",
    )
    parser.add_argument(
        "--fetch-comments",
        action="store_true",
        help="Fetch and save the first 500 relevant top-level comments for unimported videos.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and report source counts without connecting to MySQL.",
    )
    args = parser.parse_args()

    examples = parse_examples(args.examples)
    merged = merge_sources(examples, args.header)
    phrase_video_count = sum(len(phrase.videos) for phrase in merged)
    if args.dry_run:
        print(
            f"Validated {len(merged)} phrases across 7 categories and "
            f"{phrase_video_count} phrase/video associations."
        )
        return 0

    with SessionLocal() as session:
        import_summary = load_legacy_content(session, args.examples, args.header)
        print(
            f"Imported {import_summary['phrases']} phrases and "
            f"added {import_summary['videos_added']} videos across "
            f"{import_summary['categories']} categories."
        )

        if not args.fetch_comments:
            return 0
        if not settings.youtube_api_key:
            print("YOUTUBE_API_KEY is required to fetch comments.", file=sys.stderr)
            return 2

        videos = session.scalars(
            select(Video)
            .where(Video.status == "approved", Video.comments_imported.is_(False))
            .order_by(Video.id)
        ).all()
        failures: list[str] = []
        for video in videos:
            try:
                comments = fetch_top_level_comments(
                    video.youtube_video_id,
                    settings.youtube_api_key,
                )
                count = _store_comments(session, video, comments)
                print(f"{video.youtube_video_id}: stored {count} comments.")
            except (httpx.HTTPError, ValueError) as error:
                session.rollback()
                message = f"{video.youtube_video_id}: {error}"
                failures.append(message)
                print(f"Comment import failed: {message}", file=sys.stderr)

        if failures:
            print(
                f"{len(failures)} of {len(videos)} video comment imports failed; "
                "the videos remain available for an explicit retry.",
                file=sys.stderr,
            )
            return 1
        print(f"Comment import complete for {len(videos)} videos.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

