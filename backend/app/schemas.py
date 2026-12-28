from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class VoteInput(BaseModel):
    vote: Literal[-1, 1]


class PhraseSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    category_id: int = Field(gt=0)
    phrase: str = Field(min_length=2, max_length=1000)
    translation: str = Field(min_length=1, max_length=10000)
    subtext: str = Field(min_length=1, max_length=10000)
    impact: str = Field(min_length=1, max_length=10000)
    long_term_trust: str = Field(min_length=1, max_length=10000)
    counter_response: str = Field(min_length=1, max_length=10000)


class VideoSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(min_length=8, max_length=1000)


class CommentSubmission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    text: str = Field(min_length=1, max_length=5000)


class AdminLogin(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=500)


class ReviewInput(BaseModel):
    action: Literal["approve", "reject"]


class AdminRestoreInput(BaseModel):
    confirm_vote_reset: Literal[True]


class AccountRegister(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class AccountLogin(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class EmailInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    email: EmailStr


class EmailChangeInput(EmailInput):
    password: str | None = Field(default=None, max_length=128)


class TokenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=32, max_length=128)


class PasswordResetInput(TokenInput):
    password: str = Field(min_length=12, max_length=128)


class PasswordChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class AccountDeleteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str | None = Field(default=None, max_length=128)

