from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware
from pwdlib import PasswordHash

from .config import settings
from .database import Base, engine, get_session
from .models import (
    Category,
    Comment,
    CommentVote,
    Phrase,
    PhraseVote,
    PhraseVideo,
    Video,
    VideoVote,
)
from .schemas import (
    AdminLogin,
    AdminRestoreInput,
    CommentSubmission,
    PhraseSubmission,
    ReviewInput,
    VideoSubmission,
    VoteInput,
)
from .youtube import YouTubeCommentData, fetch_top_level_comments, parse_video_url

logger = logging.getLogger(__name__)
password_hasher = PasswordHash.recommended()
STATIC_DIR = Path(__file__).parent / "static"
UNDO_WINDOW = timedelta(seconds=5)
COMMENT_PAGE_SIZE = 50

app = FastAPI(
    title="Copsplaining phrase API",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-CSRF-Token"],
)
app.mount("/admin-assets", StaticFiles(directory=STATIC_DIR), name="admin-assets")
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    session_cookie="copsplaining_admin",
    same_site="strict",
    https_only=settings.is_production,
    max_age=60 * 60 * 8,
)

VOTE_TABLES: dict[str, tuple[type[Any], str, type[Any]]] = {
    "phrase": (Phrase, "phrase_id", PhraseVote),
    "video": (Video, "video_id", VideoVote),
    "comment": (Comment, "comment_id", CommentVote),
}
CONTENT_TABLES: dict[str, type[Any]] = {
    "phrase": Phrase,
    "video": PhraseVideo,
    "comment": Comment,
}


@app.on_event("startup")
def start_application() -> None:
    if settings.is_production and settings.session_secret == "development-only-change-me":
        raise RuntimeError("SESSION_SECRET must be configured for production.")
    if settings.is_production and (
        not settings.admin_username or not settings.admin_password_hash
    ):
        raise RuntimeError("ADMIN_USERNAME and ADMIN_PASSWORD_HASH must be configured for production.")
    if (
        settings.is_production
        and settings.database_url.startswith("mysql")
        and not settings.database_ssl_ca
    ):
        raise RuntimeError("DATABASE_SSL_CA must point to the DigitalOcean MySQL CA certificate.")
    if not settings.is_production:
        Base.metadata.create_all(bind=engine)


def current_ip(request: Request) -> str:
    candidate = request.client.host if request.client else ""
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        forwarded_candidates = [part.strip() for part in forwarded.split(",") if part.strip()]
        if forwarded_candidates:
            candidate = forwarded_candidates[-1]

    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError as error:
        logger.warning("Could not determine a valid client IP address.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A valid client IP address could not be determined.",
        ) from error


def vote_total(session: Session, vote_model: type[Any], foreign_key: str, item_id: int) -> int:
    expression = func.coalesce(func.sum(vote_model.vote), 0)
    value = session.scalar(
        select(expression).where(getattr(vote_model, foreign_key) == item_id)
    )
    return int(value or 0)


def votes_for_ids(
    session: Session,
    vote_model: type[Any],
    foreign_key: str,
    item_ids: list[int],
) -> dict[int, int]:
    if not item_ids:
        return {}
    rows = session.execute(
        select(getattr(vote_model, foreign_key), func.sum(vote_model.vote))
        .where(getattr(vote_model, foreign_key).in_(item_ids))
        .group_by(getattr(vote_model, foreign_key))
    )
    return {int(item_id): int(total or 0) for item_id, total in rows}


def has_visible_video_link(session: Session, video_id: int) -> bool:
    hidden_phrase_ids = (
        select(PhraseVote.phrase_id)
        .group_by(PhraseVote.phrase_id)
        .having(func.sum(PhraseVote.vote) < 0)
    )
    visible_link_id = session.scalar(
        select(PhraseVideo.id)
        .join(Phrase, Phrase.id == PhraseVideo.phrase_id)
        .where(
            PhraseVideo.video_id == video_id,
            PhraseVideo.status == "approved",
            Phrase.status == "approved",
            Phrase.id.not_in(hidden_phrase_ids),
        )
        .limit(1)
    )
    return visible_link_id is not None


def current_votes_for_ids(
    session: Session,
    vote_model: type[Any],
    foreign_key: str,
    item_ids: list[int],
    ip_address: str,
) -> dict[int, int]:
    if not item_ids:
        return {}
    rows = session.execute(
        select(getattr(vote_model, foreign_key), vote_model.vote).where(
            getattr(vote_model, foreign_key).in_(item_ids),
            vote_model.ip_address == ip_address,
        )
    )
    return {int(item_id): int(vote) for item_id, vote in rows}


def comment_dict(
    comment: Comment,
    score: int,
    own_vote: int,
) -> dict[str, Any]:
    return {
        "id": comment.id,
        "author": comment.author_name,
        "text": comment.text,
        "youtube_likes": comment.youtube_like_count,
        "vote_total": score,
        "my_vote": own_vote,
        "origin": comment.origin,
        "published_at": comment.published_at.isoformat() if comment.published_at else None,
    }


@app.get("/api/v1/health")
def health(session: Session = Depends(get_session)) -> dict[str, str]:
    session.execute(select(1))
    return {"status": "ok"}


@app.get("/api/v1/phrases")
def list_phrases(
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    ip_address = current_ip(request)
    categories = session.scalars(select(Category).order_by(Category.id)).all()
    phrases = session.scalars(
        select(Phrase)
        .where(Phrase.status == "approved")
        .order_by(Phrase.category_id, Phrase.source_order, Phrase.id)
    ).all()
    phrase_ids = [phrase.id for phrase in phrases]
    phrase_totals = votes_for_ids(session, PhraseVote, "phrase_id", phrase_ids)
    phrase_user_votes = current_votes_for_ids(
        session, PhraseVote, "phrase_id", phrase_ids, ip_address
    )
    visible_phrases = [phrase for phrase in phrases if phrase_totals.get(phrase.id, 0) >= 0]
    visible_phrase_ids = [phrase.id for phrase in visible_phrases]

    video_links = (
        session.execute(
            select(PhraseVideo, Video)
            .join(Video, PhraseVideo.video_id == Video.id)
            .where(
                PhraseVideo.phrase_id.in_(visible_phrase_ids),
                PhraseVideo.status == "approved",
                Video.status == "approved",
            )
            .order_by(PhraseVideo.phrase_id, PhraseVideo.source_order, PhraseVideo.id)
        ).all()
        if visible_phrase_ids
        else []
    )
    videos_by_id = {video.id: video for _, video in video_links}
    video_ids = list(videos_by_id)
    video_totals = votes_for_ids(session, VideoVote, "video_id", video_ids)
    video_user_votes = current_votes_for_ids(
        session, VideoVote, "video_id", video_ids, ip_address
    )

    videos_by_phrase: dict[int, list[dict[str, Any]]] = {}
    for link, video in video_links:
        total = video_totals.get(video.id, 0)
        if total < 0:
            continue
        videos_by_phrase.setdefault(link.phrase_id, []).append(
            {
                "id": video.id,
                "youtube_id": video.youtube_video_id,
                "url": link.url,
                "title": video.title or video.youtube_video_id,
                "vote_total": total,
                "my_vote": video_user_votes.get(video.id, 0),
                "source_order": link.source_order,
            }
        )

    phrases_by_category: dict[int, list[dict[str, Any]]] = {}
    for phrase in visible_phrases:
        phrase_videos = videos_by_phrase.get(phrase.id, [])
        phrase_videos.sort(key=lambda video: (-video["vote_total"], video["source_order"], video["id"]))
        phrases_by_category.setdefault(phrase.category_id, []).append(
            {
                "id": phrase.id,
                "phrase": phrase.phrase,
                "translation": phrase.translation,
                "subtext": phrase.subtext,
                "impact": phrase.impact,
                "long_term_trust": phrase.long_term_trust,
                "counter_response": phrase.counter_response,
                "source_order": phrase.source_order,
                "vote_total": phrase_totals.get(phrase.id, 0),
                "my_vote": phrase_user_votes.get(phrase.id, 0),
                "videos": phrase_videos,
            }
        )

    result: list[dict[str, Any]] = []
    for category in categories:
        category_phrases = phrases_by_category.get(category.id, [])
        category_phrases.sort(
            key=lambda phrase: (
                -phrase["vote_total"],
                phrase["source_order"],
                phrase["id"],
            )
        )
        result.append(
            {
                "id": category.id,
                "name": category.category,
                "phrases": category_phrases,
            }
        )
    return {"categories": result}


@app.get("/api/v1/videos/{video_id}/comments")
def list_comments(
    video_id: int,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=COMMENT_PAGE_SIZE, ge=1, le=COMMENT_PAGE_SIZE),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    video = session.get(Video, video_id)
    if video is None or video.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    if vote_total(session, VideoVote, "video_id", video.id) < 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    if not has_visible_video_link(session, video.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")

    ip_address = current_ip(request)
    score = func.coalesce(func.sum(CommentVote.vote), 0).label("vote_total")
    rows = session.execute(
        select(Comment, score)
        .outerjoin(CommentVote, CommentVote.comment_id == Comment.id)
        .where(Comment.video_id == video.id, Comment.status == "approved")
        .group_by(Comment.id)
        .order_by(score.desc(), Comment.source_order.asc(), Comment.id.asc())
        .offset(offset)
        .limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    comment_ids = [comment.id for comment, _ in page]
    own_votes = current_votes_for_ids(
        session, CommentVote, "comment_id", comment_ids, ip_address
    )
    return {
        "comments": [
            comment_dict(comment, int(total or 0), own_votes.get(comment.id, 0))
            for comment, total in page
        ],
        "next_offset": offset + len(page) if has_more else None,
        "has_more": has_more,
    }


@app.post("/api/v1/votes/{entity_type}/{item_id}")
def cast_vote(
    entity_type: str,
    item_id: int,
    payload: VoteInput,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    spec = VOTE_TABLES.get(entity_type)
    if spec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")
    entity_model, foreign_key, vote_model = spec
    item = session.get(entity_model, item_id)
    if item is None or item.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")

    if vote_total(session, vote_model, foreign_key, item_id) < 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")
    if entity_type == "video":
        if not has_visible_video_link(session, item.id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")
    elif entity_type == "comment":
        parent_video = session.get(Video, item.video_id)
        if (
            parent_video is None
            or parent_video.status != "approved"
            or vote_total(session, VideoVote, "video_id", parent_video.id) < 0
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")
        if not has_visible_video_link(session, parent_video.id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")

    ip_address = current_ip(request)
    existing = session.scalar(
        select(vote_model).where(
            getattr(vote_model, foreign_key) == item_id,
            vote_model.ip_address == ip_address,
        )
    )
    now = datetime.now(timezone.utc)
    if existing is None:
        session.add(
            vote_model(
                **{foreign_key: item_id},
                ip_address=ip_address,
                vote=payload.vote,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        existing.vote = payload.vote
        existing.updated_at = now

    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.scalar(
            select(vote_model).where(
                getattr(vote_model, foreign_key) == item_id,
                vote_model.ip_address == ip_address,
            )
        )
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The vote could not be saved; please retry.",
            )
        existing.vote = payload.vote
        existing.updated_at = now
        session.commit()

    total = vote_total(session, vote_model, foreign_key, item_id)
    return {
        "vote_total": total,
        "my_vote": payload.vote,
        "hidden": total < 0,
        "undo_expires_at": (now + UNDO_WINDOW).isoformat(),
    }


@app.post("/api/v1/votes/{entity_type}/{item_id}/undo")
def undo_vote(
    entity_type: str,
    item_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    spec = VOTE_TABLES.get(entity_type)
    if spec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Vote target not found.")
    _, foreign_key, vote_model = spec
    ip_address = current_ip(request)
    existing = session.scalar(
        select(vote_model).where(
            getattr(vote_model, foreign_key) == item_id,
            vote_model.ip_address == ip_address,
        )
    )
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recent vote not found.")

    updated_at = existing.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if now - updated_at > UNDO_WINDOW:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The five-second undo window has expired.",
        )

    session.delete(existing)
    session.commit()
    total = vote_total(session, vote_model, foreign_key, item_id)
    return {"vote_total": total, "my_vote": 0, "hidden": total < 0}


def require_csrf(request: Request) -> None:
    expected = request.session.get("csrf_token")
    received = request.headers.get("x-csrf-token", "")
    if not expected or not hmac.compare_digest(str(expected), received):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token.")


def require_admin(request: Request) -> None:
    if request.session.get("admin") is not True:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin login required.")


def parse_published_at(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def store_youtube_comments(
    session: Session,
    video: Video,
    comments: list[YouTubeCommentData],
) -> int:
    for comment in comments:
        session.add(
            Comment(
                video_id=video.id,
                youtube_comment_id=comment.comment_id,
                author_name=comment.author_name,
                text=comment.text,
                youtube_like_count=comment.like_count,
                source_order=comment.source_order,
                origin="youtube",
                status="approved",
                published_at=parse_published_at(comment.published_at),
            )
        )
    video.comments_imported = True
    session.commit()
    return len(comments)


@app.get("/api/v1/admin/session")
def admin_session(request: Request) -> dict[str, Any]:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = token
    return {"authenticated": request.session.get("admin") is True, "csrf_token": token}


@app.post("/api/v1/admin/login")
def admin_login(
    request: Request,
    payload: AdminLogin,
) -> dict[str, bool | str]:
    require_csrf(request)
    if not settings.admin_username or not settings.admin_password_hash:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin credentials are not configured.",
        )

    username_ok = hmac.compare_digest(payload.username, settings.admin_username)
    try:
        password_ok = password_hasher.verify(payload.password, settings.admin_password_hash)
    except ValueError:
        logger.error("The configured administrator password hash is invalid.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin password hash configuration is invalid.",
        )
    if not username_ok or not password_ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

    request.session.clear()
    request.session["admin"] = True
    request.session["csrf_token"] = secrets.token_urlsafe(32)
    return {"authenticated": True, "csrf_token": request.session["csrf_token"]}


@app.post("/api/v1/admin/logout")
def admin_logout(request: Request) -> dict[str, bool]:
    require_admin(request)
    require_csrf(request)
    request.session.clear()
    return {"authenticated": False}


@app.get("/api/v1/admin/pending")
def admin_pending(
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    require_admin(request)
    phrases = session.scalars(
        select(Phrase).where(Phrase.status == "pending").order_by(Phrase.submitted_at)
    ).all()
    videos = session.scalars(
        select(PhraseVideo)
        .where(PhraseVideo.status == "pending")
        .order_by(PhraseVideo.submitted_at)
    ).all()
    comments = session.scalars(
        select(Comment).where(Comment.status == "pending").order_by(Comment.submitted_at)
    ).all()
    return {
        "phrases": [
            {
                "id": item.id,
                "category": item.category.category,
                "phrase": item.phrase,
                "translation": item.translation,
                "subtext": item.subtext,
                "impact": item.impact,
                "long_term_trust": item.long_term_trust,
                "counter_response": item.counter_response,
            }
            for item in phrases
        ],
        "videos": [
            {
                "id": item.id,
                "video_id": item.video_id,
                "phrase": item.phrase.phrase,
                "youtube_id": item.video.youtube_video_id,
                "url": item.url,
            }
            for item in videos
        ],
        "comments": [
            {
                "id": item.id,
                "video_id": item.video_id,
                "video": item.video.youtube_video_id,
                "author": item.author_name,
                "text": item.text,
            }
            for item in comments
        ],
    }


@app.post("/api/v1/admin/review/{entity_type}/{item_id}")
def review_submission(
    entity_type: str,
    item_id: int,
    payload: ReviewInput,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    require_admin(request)
    require_csrf(request)
    model = CONTENT_TABLES.get(entity_type)
    if model is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found.")
    item = session.get(model, item_id)
    if item is None or item.status != "pending":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Submission not found.")

    video = item.video if entity_type == "video" else None
    if (
        entity_type == "video"
        and payload.action == "approve"
        and video is not None
        and not video.comments_imported
        and not settings.youtube_api_key
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="YOUTUBE_API_KEY is required before approving a video.",
        )

    item.status = "approved" if payload.action == "approve" else "rejected"
    if entity_type == "video" and video is not None and payload.action == "approve":
        video.status = "approved"
    elif entity_type == "video" and video is not None:
        remaining_link = session.scalar(
            select(PhraseVideo.id).where(
                PhraseVideo.video_id == video.id,
                PhraseVideo.status.in_(("pending", "approved")),
            )
        )
        if remaining_link is None:
            video.status = "rejected"
    session.commit()

    if entity_type == "video" and payload.action == "approve" and video is not None and not video.comments_imported:
        try:
            comments = fetch_top_level_comments(
                video.youtube_video_id,
                settings.youtube_api_key or "",
            )
            comment_count = store_youtube_comments(session, video, comments)
        except (httpx.HTTPError, ValueError) as error:
            logger.exception("YouTube comments could not be imported for video %s.", video.id)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Video link was approved, but its YouTube comments were not imported: {error}",
            ) from error
        return {"status": item.status, "comments_imported": comment_count}

    return {"status": item.status}


@app.get("/api/v1/admin/hidden")
def admin_hidden(
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    require_admin(request)
    results: list[dict[str, Any]] = []
    for entity_type, (model, foreign_key, vote_model) in VOTE_TABLES.items():
        score = func.sum(vote_model.vote).label("vote_total")
        rows = session.execute(
            select(model, score)
            .join(vote_model, getattr(vote_model, foreign_key) == model.id)
            .where(model.status == "approved")
            .group_by(model.id)
            .having(score < 0)
        )
        for item, total in rows:
            label = (
                item.phrase
                if entity_type == "phrase"
                else item.youtube_video_id
                if entity_type == "video"
                else item.text
            )
            results.append(
                {
                    "entity_type": entity_type,
                    "id": item.id,
                    "label": str(label)[:160],
                    "vote_total": int(total),
                }
            )
    return {"items": results}


@app.get("/api/v1/admin/importable-videos")
def admin_importable_videos(
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, list[dict[str, Any]]]:
    require_admin(request)
    videos = session.scalars(
        select(Video)
        .where(Video.status == "approved", Video.comments_imported.is_(False))
        .order_by(Video.id)
    ).all()
    return {
        "videos": [
            {
                "id": video.id,
                "youtube_id": video.youtube_video_id,
                "title": video.title,
            }
            for video in videos
        ]
    }


@app.post("/api/v1/admin/restore/{entity_type}/{item_id}")
def restore_hidden_item(
    entity_type: str,
    item_id: int,
    payload: AdminRestoreInput,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, int | str]:
    require_admin(request)
    require_csrf(request)
    spec = VOTE_TABLES.get(entity_type)
    if spec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hidden item not found.")
    model, foreign_key, vote_model = spec
    item = session.get(model, item_id)
    if item is None or item.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hidden item not found.")
    total = vote_total(session, vote_model, foreign_key, item_id)
    if total >= 0:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Item is not hidden.")

    for vote in session.scalars(
        select(vote_model).where(getattr(vote_model, foreign_key) == item_id)
    ).all():
        session.delete(vote)
    session.commit()
    return {"entity_type": entity_type, "id": item_id, "vote_total": 0}


@app.post("/api/v1/admin/import-comments/{video_id}")
def admin_import_comments(
    video_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, int | bool]:
    require_admin(request)
    require_csrf(request)
    if not settings.youtube_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="YOUTUBE_API_KEY is not configured.",
        )
    video = session.get(Video, video_id)
    if video is None or video.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    if video.comments_imported:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Comments were already imported.")
    try:
        comments = fetch_top_level_comments(video.youtube_video_id, settings.youtube_api_key)
    except (httpx.HTTPError, ValueError) as error:
        logger.exception("YouTube comments could not be imported for video %s.", video.id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"YouTube comments could not be imported: {error}",
        ) from error
    count = store_youtube_comments(session, video, comments)
    return {"comments_imported": count, "complete": True}


@app.post("/api/v1/submissions/phrases", status_code=status.HTTP_202_ACCEPTED)
def submit_phrase(
    payload: PhraseSubmission,
    session: Session = Depends(get_session),
) -> dict[str, int | str]:
    category = session.get(Category, payload.category_id)
    if category is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Select a valid category.")
    phrase = Phrase(
        category_id=category.id,
        phrase=payload.phrase,
        translation=payload.translation,
        subtext=payload.subtext,
        impact=payload.impact,
        long_term_trust=payload.long_term_trust,
        counter_response=payload.counter_response,
        status="pending",
        source_order=1_000_000,
    )
    session.add(phrase)
    session.commit()
    return {"id": phrase.id, "status": phrase.status}


@app.post(
    "/api/v1/phrases/{phrase_id}/videos",
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_video(
    phrase_id: int,
    payload: VideoSubmission,
    session: Session = Depends(get_session),
) -> dict[str, int | str]:
    phrase = session.get(Phrase, phrase_id)
    if phrase is None or phrase.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Phrase not found.")
    if vote_total(session, PhraseVote, "phrase_id", phrase.id) < 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Phrase not found.")
    try:
        youtube_id, canonical_url = parse_video_url(payload.url)
    except ValueError as error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)) from error
    video = session.scalar(select(Video).where(Video.youtube_video_id == youtube_id))
    if video is None:
        video = Video(
            youtube_video_id=youtube_id,
            url=canonical_url,
            title=youtube_id,
            status="pending",
        )
        session.add(video)
        session.flush()
    duplicate = session.scalar(
        select(PhraseVideo.id).where(
            PhraseVideo.phrase_id == phrase.id,
            PhraseVideo.video_id == video.id,
        )
    )
    if duplicate is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That video is already listed.")
    if video.status == "rejected":
        video.status = "pending"
    link_count = session.scalar(
        select(func.count()).select_from(PhraseVideo).where(PhraseVideo.phrase_id == phrase.id)
    ) or 0
    link = PhraseVideo(
        phrase_id=phrase.id,
        video_id=video.id,
        url=canonical_url,
        source_order=1_000_000 + int(link_count),
        status="pending",
    )
    session.add(link)
    session.commit()
    return {"id": link.id, "status": link.status}


@app.post(
    "/api/v1/videos/{video_id}/comments",
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_comment(
    video_id: int,
    payload: CommentSubmission,
    session: Session = Depends(get_session),
) -> dict[str, int | str]:
    video = session.get(Video, video_id)
    if video is None or video.status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    if vote_total(session, VideoVote, "video_id", video.id) < 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    if not has_visible_video_link(session, video.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    comment = Comment(
        video_id=video.id,
        author_name="Site visitor",
        text=payload.text,
        source_order=1_000_000,
        origin="local",
        status="pending",
    )
    session.add(comment)
    session.commit()
    return {"id": comment.id, "status": comment.status}


@app.get("/admin/")
def admin_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "admin.html")


@app.get("/admin")
def admin_page_redirect() -> Response:
    return Response(status_code=status.HTTP_307_TEMPORARY_REDIRECT, headers={"Location": "/admin/"})

