from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import httpx

YOUTUBE_API_URL = "https://www.googleapis.com/youtube/v3/commentThreads"
VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


@dataclass(frozen=True)
class YouTubeCommentData:
    comment_id: str
    author_name: str
    text: str
    like_count: int
    published_at: str | None
    source_order: int


def parse_video_url(raw_url: str) -> tuple[str, str]:
    parsed = urlparse(raw_url.strip())
    hostname = (parsed.hostname or "").lower().removeprefix("www.")
    if hostname not in {"youtube.com", "m.youtube.com", "youtu.be", "youtube-nocookie.com"}:
        raise ValueError("Enter a valid YouTube video URL.")

    path_parts = [part for part in parsed.path.split("/") if part]
    if hostname == "youtu.be":
        video_id = path_parts[0] if path_parts else ""
    elif parsed.path.rstrip("/") == "/watch":
        video_id = parse_qs(parsed.query).get("v", [""])[0]
    elif len(path_parts) >= 2 and path_parts[0] in {"embed", "live", "shorts"}:
        video_id = path_parts[1]
    else:
        video_id = ""

    if not VIDEO_ID_PATTERN.fullmatch(video_id):
        raise ValueError("The URL does not contain a valid YouTube video ID.")

    start = parse_qs(parsed.query).get("t", parse_qs(parsed.query).get("start", [""]))[0]
    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    if start.isdigit():
        canonical_url += f"&t={start}s"
    return video_id, canonical_url


def fetch_top_level_comments(
    video_id: str,
    api_key: str,
    *,
    max_comments: int = 500,
    timeout_seconds: float = 20,
) -> list[YouTubeCommentData]:
    comments: list[YouTubeCommentData] = []
    page_token: str | None = None

    with httpx.Client(timeout=timeout_seconds) as client:
        while len(comments) < max_comments:
            params: dict[str, str | int] = {
                "key": api_key,
                "part": "snippet",
                "videoId": video_id,
                "order": "relevance",
                "maxResults": min(100, max_comments - len(comments)),
            }
            if page_token:
                params["pageToken"] = page_token

            response = client.get(YOUTUBE_API_URL, params=params)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError(f"YouTube returned an invalid comments response for {video_id}.")

            for item in payload["items"]:
                snippet = item.get("snippet", {}).get("topLevelComment", {})
                comment = snippet.get("snippet", {})
                comment_id = snippet.get("id") or item.get("id")
                text = comment.get("textOriginal") or comment.get("textDisplay")
                if not comment_id or not isinstance(text, str):
                    raise ValueError(f"YouTube returned an incomplete comment for {video_id}.")
                comments.append(
                    YouTubeCommentData(
                        comment_id=str(comment_id),
                        author_name=str(comment.get("authorDisplayName") or "YouTube user")[:200],
                        text=text,
                        like_count=max(0, int(comment.get("likeCount") or 0)),
                        published_at=comment.get("publishedAt"),
                        source_order=len(comments),
                    )
                )
                if len(comments) == max_comments:
                    break

            page_token = payload.get("nextPageToken")
            if not page_token:
                break

    return comments

