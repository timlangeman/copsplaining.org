from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.mysql import TINYINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class VoteValueType(TypeDecorator[int]):
    impl = SmallInteger
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "mysql":
            return dialect.type_descriptor(TINYINT())
        return dialect.type_descriptor(SmallInteger())


class Category(Base):
    __tablename__ = "category"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    phrases: Mapped[list[Phrase]] = relationship(back_populates="category")


class Phrase(Base):
    __tablename__ = "phrases"
    __table_args__ = (
        UniqueConstraint("source_key", name="uq_phrases_source_key"),
        Index("ix_phrases_category_status_order", "category_id", "status", "source_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("category.id"), nullable=False)
    phrase: Mapped[str] = mapped_column(String(1000), nullable=False)
    translation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    subtext: Mapped[str] = mapped_column(Text, nullable=False, default="")
    impact: Mapped[str] = mapped_column(Text, nullable=False, default="")
    long_term_trust: Mapped[str] = mapped_column(Text, nullable=False, default="")
    counter_response: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="approved")
    source_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    category: Mapped[Category] = relationship(back_populates="phrases")
    video_links: Mapped[list[PhraseVideo]] = relationship(back_populates="phrase")


class PhraseVideo(Base):
    __tablename__ = "phrase_videos"
    __table_args__ = (
        UniqueConstraint("phrase_id", "video_id", name="uq_phrase_videos_link"),
        Index("ix_phrase_videos_phrase_status_order", "phrase_id", "status", "source_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phrase_id: Mapped[int] = mapped_column(ForeignKey("phrases.id"), nullable=False)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="approved")
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    phrase: Mapped[Phrase] = relationship(back_populates="video_links")
    video: Mapped[Video] = relationship(back_populates="phrase_links")


class Video(Base):
    __tablename__ = "videos"
    __table_args__ = (
        UniqueConstraint("youtube_video_id", name="uq_videos_youtube_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    youtube_video_id: Mapped[str] = mapped_column(String(20), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    channel_title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="approved")
    comments_imported: Mapped[bool] = mapped_column(nullable=False, default=False)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    phrase_links: Mapped[list[PhraseVideo]] = relationship(back_populates="video")
    comments: Mapped[list[Comment]] = relationship(back_populates="video")


class Comment(Base):
    __tablename__ = "comments"
    __table_args__ = (
        UniqueConstraint("youtube_comment_id", name="uq_comments_youtube_id"),
        Index("ix_comments_video_status_order", "video_id", "status", "source_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), nullable=False)
    youtube_comment_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    author_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    youtube_like_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="youtube")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="approved")
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    video: Mapped[Video] = relationship(back_populates="comments")


class PhraseVote(Base):
    __tablename__ = "phrase_votes"
    __table_args__ = (
        UniqueConstraint("phrase_id", "ip_address", name="uq_phrase_vote_ip"),
        CheckConstraint("vote IN (-1, 1)", name="ck_phrase_vote_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phrase_id: Mapped[int] = mapped_column(ForeignKey("phrases.id"), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    vote: Mapped[int] = mapped_column(VoteValueType(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class VideoVote(Base):
    __tablename__ = "video_votes"
    __table_args__ = (
        UniqueConstraint("video_id", "ip_address", name="uq_video_vote_ip"),
        CheckConstraint("vote IN (-1, 1)", name="ck_video_vote_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id"), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    vote: Mapped[int] = mapped_column(VoteValueType(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CommentVote(Base):
    __tablename__ = "comment_votes"
    __table_args__ = (
        UniqueConstraint("comment_id", "ip_address", name="uq_comment_vote_ip"),
        CheckConstraint("vote IN (-1, 1)", name="ck_comment_vote_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    comment_id: Mapped[int] = mapped_column(ForeignKey("comments.id"), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    vote: Mapped[int] = mapped_column(VoteValueType(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

