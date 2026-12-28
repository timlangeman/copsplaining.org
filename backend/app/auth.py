from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote

import httpx
from authlib.integrations.starlette_client import OAuth
from authlib.integrations.base_client.errors import OAuthError
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pwdlib import PasswordHash
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .database import get_session
from .models import (
    AuthToken,
    CommentVote,
    LoginEvent,
    OAuthIdentity,
    PhraseVote,
    User,
    VideoVote,
)
from .schemas import (
    AccountDeleteInput,
    AccountLogin,
    AccountRegister,
    EmailChangeInput,
    EmailInput,
    PasswordChangeInput,
    PasswordResetInput,
    TokenInput,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["account"])
hasher = PasswordHash.recommended()
TOKEN_TTLS = {"verify_email": timedelta(hours=24), "password_reset": timedelta(minutes=30), "change_email": timedelta(hours=24)}
LOGIN_RETENTION = timedelta(days=90)
LOGIN_WINDOW = timedelta(minutes=15)
oauth = OAuth()

if settings.google_client_id and settings.google_client_secret:
    oauth.register(
        name="google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )
if settings.github_client_id and settings.github_client_secret:
    oauth.register(
        name="github",
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        authorize_url="https://github.com/login/oauth/authorize",
        access_token_url="https://github.com/login/oauth/access_token",
        api_base_url="https://api.github.com/",
        client_kwargs={"scope": "read:user user:email"},
    )


def _normal_email(email: str) -> str:
    return email.strip().casefold()


def _fingerprint(value: str) -> str:
    return hmac.new(
        settings.session_secret.encode(), value.encode(), hashlib.sha256
    ).hexdigest()


def _request_ip(request: Request) -> str:
    import ipaddress

    candidate = request.client.host if request.client else ""
    if settings.trust_proxy_headers:
        values = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
        if values:
            candidate = values[-1]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError as error:
        raise HTTPException(status_code=400, detail="A valid client IP could not be determined.") from error


def _purge_expired(session: Session, now: datetime) -> None:
    session.execute(delete(LoginEvent).where(LoginEvent.created_at < now - LOGIN_RETENTION))
    session.execute(delete(AuthToken).where(AuthToken.expires_at < now))


def _record_login(
    session: Session,
    request: Request,
    user: User | None,
    email: str,
    successful: bool,
    event_type: str = "login",
) -> None:
    now = datetime.now(timezone.utc)
    session.add(
        LoginEvent(
            user_id=user.id if user else None,
            email_fingerprint=_fingerprint(_normal_email(email)),
            ip_address=_request_ip(request),
            event_type=event_type,
            successful=successful,
            created_at=now,
        )
    )
    _purge_expired(session, now)
    session.commit()


def _check_throttle(
    session: Session, request: Request, email: str, event_type: str, maximum: int
) -> None:
    now = datetime.now(timezone.utc)
    _purge_expired(session, now)
    count = session.scalar(
        select(func.count()).select_from(LoginEvent).where(
            LoginEvent.ip_address == _request_ip(request),
            LoginEvent.email_fingerprint == _fingerprint(_normal_email(email)),
            LoginEvent.event_type == event_type,
            LoginEvent.created_at >= now - LOGIN_WINDOW,
        )
    ) or 0
    if count >= maximum:
        raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")


def require_csrf(request: Request) -> None:
    expected = request.session.get("csrf_token")
    received = request.headers.get("x-csrf-token", "")
    if not expected or not hmac.compare_digest(str(expected), received):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")


def get_optional_user(
    request: Request, session: Session = Depends(get_session)
) -> User | None:
    user_id = request.session.get("user_id")
    if not isinstance(user_id, int):
        return None
    user = session.get(User, user_id)
    if (
        user is None
        or not user.active
        or request.session.get("session_version") != user.session_version
    ):
        request.session.pop("user_id", None)
        return None
    return user


def require_user(user: User | None = Depends(get_optional_user)) -> User:
    if user is None or not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in with a verified account to vote.",
        )
    return user


def _new_session(request: Request, user: User) -> None:
    request.session.clear()
    request.session.update(
        user_id=user.id,
        session_version=user.session_version,
        auth_time=int(datetime.now(timezone.utc).timestamp()),
        csrf_token=secrets.token_urlsafe(32),
    )


def _recent_auth(request: Request) -> bool:
    auth_time = request.session.get("auth_time", 0)
    return (
        isinstance(auth_time, int)
        and datetime.now(timezone.utc).timestamp() - auth_time < 600
    )


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _mail_configured() -> bool:
    return bool(settings.smtp_host and settings.smtp_from_email)


def _send_email(recipient: str, subject: str, text: str) -> None:
    if not _mail_configured():
        raise RuntimeError("Transactional email is not configured.")
    message = EmailMessage()
    message["From"] = settings.smtp_from_email
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(text)
    context = ssl.create_default_context()
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as client:
        if settings.smtp_starttls:
            client.starttls(context=context)
        if settings.smtp_username:
            client.login(settings.smtp_username, settings.smtp_password)
        client.send_message(message)


def _issue_token(
    session: Session, user: User, purpose: str, *, new_email: str | None = None
) -> str:
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    session.add(
        AuthToken(
            user_id=user.id,
            token_hash=_token_digest(raw_token),
            purpose=purpose,
            new_email=new_email,
            expires_at=now + TOKEN_TTLS[purpose],
            created_at=now,
        )
    )
    session.flush()
    return raw_token


def _send_action_link(email: str, purpose: str, token: str) -> None:
    label = {
        "verify_email": "verify your email address",
        "password_reset": "reset your password",
        "change_email": "confirm your new email address",
    }[purpose]
    link = settings.frontend_base_url + "#" + purpose + "=" + quote(token)
    _send_email(email, "Copsplaining account: " + label, f"Use this one-time link to {label}:\n\n{link}\n\nIf you did not request this, you can ignore this message.")


def _consume_token(session: Session, raw_token: str, purpose: str) -> AuthToken:
    now = datetime.now(timezone.utc)
    result = session.execute(
        update(AuthToken)
        .where(
            AuthToken.token_hash == _token_digest(raw_token),
            AuthToken.purpose == purpose,
            AuthToken.consumed_at.is_(None),
            AuthToken.expires_at > now,
        )
        .values(consumed_at=now)
    )
    if result.rowcount != 1:
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    token = session.scalar(select(AuthToken).where(AuthToken.token_hash == _token_digest(raw_token)))
    if token is None:
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    return token


@router.get("/session")
def auth_session(
    request: Request,
    user: User | None = Depends(get_optional_user),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    csrf_token = request.session.get("csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = csrf_token
    providers = []
    if settings.google_client_id and settings.google_client_secret:
        providers.append("google")
    if settings.github_client_id and settings.github_client_secret:
        providers.append("github")
    linked = []
    if user:
        linked = session.scalars(
            select(OAuthIdentity.provider)
            .where(OAuthIdentity.user_id == user.id)
            .order_by(OAuthIdentity.provider)
        ).all()
    return {
        "authenticated": bool(user and user.email_verified),
        "user": {"email": user.email} if user and user.email_verified else None,
        "providers": providers,
        "linked_providers": linked,
        "csrf_token": csrf_token,
    }


@router.post("/register", status_code=202)
def register(
    payload: AccountRegister,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    require_csrf(request)
    if not _mail_configured():
        raise HTTPException(status_code=503, detail="Account email is not configured.")
    email = _normal_email(str(payload.email))
    _check_throttle(session, request, email, "register", 3)
    _record_login(session, request, None, email, False, "register")
    if session.scalar(select(User.id).where(User.email == email)):
        return {"message": "If that address can be registered, a verification email will be sent."}
    now = datetime.now(timezone.utc)
    user = User(email=email, password_hash=hasher.hash(payload.password), created_at=now)
    session.add(user)
    try:
        session.flush()
        token = _issue_token(session, user, "verify_email")
        session.commit()
        _send_action_link(email, "verify_email", token)
    except (IntegrityError, OSError, smtplib.SMTPException, RuntimeError) as error:
        session.rollback()
        logger.warning("Account registration email could not be completed.")
        if isinstance(error, IntegrityError):
            return {"message": "If that address can be registered, a verification email will be sent."}
        raise HTTPException(status_code=502, detail="Verification email could not be sent.") from error
    return {"message": "Check your email for a verification link."}


@router.post("/verify-email")
def verify_email(payload: TokenInput, request: Request, session: Session = Depends(get_session)) -> dict[str, str]:
    token = _consume_token(session, payload.token, "verify_email")
    user = session.get(User, token.user_id)
    if user is None or not user.active:
        session.rollback()
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    user.email_verified = True
    user.session_version += 1
    session.commit()
    _new_session(request, user)
    return {"message": "Email verified. You are signed in."}


@router.post("/login")
def login(
    payload: AccountLogin,
    request: Request,
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    require_csrf(request)
    email = _normal_email(str(payload.email))
    fingerprint = _fingerprint(email)
    ip_address = _request_ip(request)
    cutoff = datetime.now(timezone.utc) - LOGIN_WINDOW
    recent_failures = session.scalar(
        select(func.count()).select_from(LoginEvent).where(
            LoginEvent.ip_address == ip_address,
            LoginEvent.email_fingerprint == fingerprint,
            LoginEvent.event_type == "login",
            LoginEvent.successful.is_(False),
            LoginEvent.created_at >= cutoff,
        )
    ) or 0
    if recent_failures >= 8:
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Try again later.")
    user = session.scalar(select(User).where(User.email == email))
    password_ok = False
    if user and user.password_hash:
        try:
            password_ok = hasher.verify(payload.password, user.password_hash)
        except ValueError:
            logger.error("A stored account password hash could not be verified.")
    if not user or not password_ok:
        _record_login(session, request, None, email, False)
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    if not user.active:
        _record_login(session, request, None, email, False)
        raise HTTPException(status_code=403, detail="This account is disabled.")
    if not user.email_verified:
        _record_login(session, request, None, email, False)
        raise HTTPException(status_code=403, detail="Verify your email address before signing in.")
    _record_login(session, request, user, email, True)
    _new_session(request, user)
    return {"authenticated": True, "email": user.email, "csrf_token": request.session["csrf_token"]}


@router.post("/logout")
def logout(request: Request, user: User = Depends(require_user)) -> dict[str, bool]:
    del user
    require_csrf(request)
    request.session.clear()
    return {"authenticated": False}


@router.post("/resend-verification", status_code=202)
def resend_verification(
    payload: EmailInput, request: Request, session: Session = Depends(get_session)
) -> dict[str, str]:
    require_csrf(request)
    if not _mail_configured():
        raise HTTPException(status_code=503, detail="Account email is not configured.")
    email = _normal_email(str(payload.email))
    _check_throttle(session, request, email, "verify_email", 3)
    _record_login(session, request, None, email, False, "verify_email")
    user = session.scalar(select(User).where(User.email == email, User.email_verified.is_(False)))
    if user and _mail_configured():
        token = _issue_token(session, user, "verify_email")
        session.commit()
        try:
            _send_action_link(email, "verify_email", token)
        except (OSError, smtplib.SMTPException) as error:
            logger.exception("Verification email delivery failed.")
            raise HTTPException(status_code=502, detail="Verification email could not be sent.") from error
    return {"message": "If the address needs verification, a verification email will be sent."}


@router.post("/password-reset/request", status_code=202)
def request_password_reset(
    payload: EmailInput, request: Request, session: Session = Depends(get_session)
) -> dict[str, str]:
    require_csrf(request)
    if not _mail_configured():
        raise HTTPException(status_code=503, detail="Account email is not configured.")
    email = _normal_email(str(payload.email))
    _check_throttle(session, request, email, "password_reset", 3)
    _record_login(session, request, None, email, False, "password_reset")
    user = session.scalar(select(User).where(User.email == email, User.email_verified.is_(True)))
    if user and user.password_hash:
        token = _issue_token(session, user, "password_reset")
        session.commit()
        try:
            _send_action_link(email, "password_reset", token)
        except (OSError, smtplib.SMTPException) as error:
            logger.exception("Password reset email delivery failed.")
            raise HTTPException(status_code=502, detail="Password reset email could not be sent.") from error
    return {"message": "If the account exists, password reset instructions will be sent."}


@router.post("/password-reset/complete")
def complete_password_reset(
    payload: PasswordResetInput, request: Request, session: Session = Depends(get_session)
) -> dict[str, str]:
    require_csrf(request)
    token = _consume_token(session, payload.token, "password_reset")
    user = session.get(User, token.user_id)
    if user is None:
        session.rollback()
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    user.password_hash = hasher.hash(payload.password)
    user.session_version += 1
    session.commit()
    _new_session(request, user)
    return {"message": "Password changed. You are signed in."}


@router.post("/email/change", status_code=202)
def change_email(
    payload: EmailChangeInput,
    request: Request,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    require_csrf(request)
    if not _mail_configured():
        raise HTTPException(status_code=503, detail="Account email is not configured.")
    if user.password_hash:
        if not payload.password or not hasher.verify(payload.password, user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is required.")
    elif not _recent_auth(request):
        raise HTTPException(status_code=403, detail="Sign in again before changing your email.")
    new_email = _normal_email(str(payload.email))
    if new_email == user.email or session.scalar(select(User.id).where(User.email == new_email)):
        raise HTTPException(status_code=409, detail="That email address cannot be used.")
    token = _issue_token(session, user, "change_email", new_email=new_email)
    session.commit()
    try:
        _send_action_link(new_email, "change_email", token)
    except (OSError, smtplib.SMTPException) as error:
        logger.exception("Email change confirmation could not be sent.")
        raise HTTPException(status_code=502, detail="Confirmation email could not be sent.") from error
    return {"message": "Check the new address for a confirmation link."}


@router.post("/email/confirm")
def confirm_email_change(
    payload: TokenInput, request: Request, session: Session = Depends(get_session)
) -> dict[str, str]:
    require_csrf(request)
    token = _consume_token(session, payload.token, "change_email")
    user = session.get(User, token.user_id)
    if user is None or not token.new_email:
        session.rollback()
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    if session.scalar(select(User.id).where(User.email == token.new_email)):
        session.rollback()
        raise HTTPException(status_code=409, detail="That email address cannot be used.")
    user.email = token.new_email
    user.email_verified = True
    user.session_version += 1
    session.commit()
    _new_session(request, user)
    return {"message": "Email address updated."}


@router.post("/password/change")
def change_password(
    payload: PasswordChangeInput,
    request: Request,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    require_csrf(request)
    if not user.password_hash or not hasher.verify(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    user.password_hash = hasher.hash(payload.new_password)
    user.session_version += 1
    session.commit()
    _new_session(request, user)
    return {"message": "Password changed."}


@router.delete("/account")
def delete_account(
    payload: AccountDeleteInput,
    request: Request,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, bool]:
    require_csrf(request)
    if user.password_hash:
        if not payload.password or not hasher.verify(payload.password, user.password_hash):
            raise HTTPException(status_code=400, detail="Current password is required.")
    elif not _recent_auth(request):
        raise HTTPException(status_code=403, detail="Sign in again with your linked provider before deleting this account.")
    for vote_model in (PhraseVote, VideoVote, CommentVote):
        session.execute(
            vote_model.__table__.update()
            .where(vote_model.user_id == user.id)
            .values(user_id=None)
        )
    session.execute(
        delete(LoginEvent).where(
            or_(
                LoginEvent.user_id == user.id,
                LoginEvent.email_fingerprint == _fingerprint(user.email),
            )
        )
    )
    session.execute(delete(OAuthIdentity).where(OAuthIdentity.user_id == user.id))
    session.execute(delete(AuthToken).where(AuthToken.user_id == user.id))
    session.delete(user)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="Account deletion could not be completed.") from error
    request.session.clear()
    return {"deleted": True}


@router.get("/oauth/{provider}/start")
async def oauth_start(provider: str, request: Request, user: User | None = Depends(get_optional_user)):
    if provider not in {"google", "github"} or not getattr(oauth, provider, None):
        raise HTTPException(status_code=404, detail="Sign-in provider is not configured.")
    link = request.query_params.get("link") == "1"
    if link and (user is None or not user.email_verified):
        raise HTTPException(status_code=401, detail="Sign in before linking an account.")
    if link and not _recent_auth(request):
        raise HTTPException(status_code=403, detail="Sign in again before linking a provider.")
    request.session["oauth_link_user"] = user.id if link and user else None
    callback = f"{settings.auth_base_url}/api/v1/auth/oauth/{provider}/callback"
    return await getattr(oauth, provider).authorize_redirect(
        request, callback, code_challenge_method="S256"
    )


@router.get("/oauth/{provider}/callback")
async def oauth_callback(provider: str, request: Request, session: Session = Depends(get_session)):
    if provider not in {"google", "github"} or not getattr(oauth, provider, None):
        raise HTTPException(status_code=404, detail="Sign-in provider is not configured.")
    try:
        client = getattr(oauth, provider)
        token = await client.authorize_access_token(request)
        if provider == "google":
            profile = token.get("userinfo")
            if not profile:
                profile = await client.userinfo(token=token)
            subject = str(profile["sub"])
            email = _normal_email(str(profile["email"]))
            verified = bool(profile.get("email_verified"))
        else:
            profile_response = await client.get("user", token=token)
            profile_response.raise_for_status()
            profile = profile_response.json()
            subject = str(profile["id"])
            emails_response = await client.get("user/emails", token=token)
            emails_response.raise_for_status()
            email_rows = emails_response.json()
            primary = next(
                (row for row in email_rows if row.get("primary") and row.get("verified")),
                None,
            )
            if primary is None:
                raise ValueError("GitHub account has no primary verified email.")
            email = _normal_email(str(primary["email"]))
            verified = True
    except (OAuthError, httpx.HTTPError, KeyError, ValueError) as error:
        logger.warning("OAuth authentication failed for provider %s.", provider)
        request.session.pop("oauth_link_user", None)
        raise HTTPException(status_code=401, detail="OAuth sign-in could not be completed.") from error

    if not verified:
        raise HTTPException(status_code=403, detail="The provider did not verify this email address.")
    identity = session.scalar(
        select(OAuthIdentity).where(
            OAuthIdentity.provider == provider, OAuthIdentity.subject == subject
        )
    )
    link_user_id = request.session.pop("oauth_link_user", None)
    if link_user_id:
        user = session.get(User, link_user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="Sign in again before linking a provider.")
        if identity and identity.user_id != user.id:
            raise HTTPException(status_code=409, detail="That provider account is linked elsewhere.")
        if session.scalar(
            select(OAuthIdentity.id).where(
                OAuthIdentity.user_id == user.id, OAuthIdentity.provider == provider
            )
        ):
            raise HTTPException(status_code=409, detail="A provider account is already linked.")
        session.add(OAuthIdentity(user_id=user.id, provider=provider, subject=subject))
    elif identity:
        user = session.get(User, identity.user_id)
    else:
        if session.scalar(select(User.id).where(User.email == email)):
            raise HTTPException(status_code=409, detail="Sign in to your existing account, then link this provider.")
        user = User(email=email, email_verified=True)
        session.add(user)
        session.flush()
        session.add(OAuthIdentity(user_id=user.id, provider=provider, subject=subject))
    if user is None or not user.active:
        raise HTTPException(status_code=403, detail="This account is unavailable.")
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="This account could not be linked or created. Try again.") from error
    _record_login(session, request, user, user.email, True)
    _new_session(request, user)
    return RedirectResponse(settings.frontend_base_url + "?oauth=success", status_code=303)


@router.post("/oauth/{provider}/unlink")
def oauth_unlink(
    provider: str,
    request: Request,
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    require_csrf(request)
    if not _recent_auth(request):
        raise HTTPException(status_code=403, detail="Sign in again before unlinking a provider.")
    identity = session.scalar(
        select(OAuthIdentity).where(
            OAuthIdentity.user_id == user.id, OAuthIdentity.provider == provider
        )
    )
    if identity is None:
        raise HTTPException(status_code=404, detail="Provider is not linked.")
    if not user.password_hash:
        other_identity = session.scalar(
            select(OAuthIdentity.id).where(
                OAuthIdentity.user_id == user.id, OAuthIdentity.provider != provider
            )
        )
        if not other_identity:
            raise HTTPException(status_code=409, detail="Add another sign-in method before unlinking this provider.")
    session.delete(identity)
    session.commit()
    return {"message": "Provider unlinked."}


@router.get("/admin/suspicious-logins")
def suspicious_logins(request: Request, session: Session = Depends(get_session)) -> dict[str, list[dict[str, Any]]]:
    if request.session.get("admin") is not True:
        raise HTTPException(status_code=401, detail="Admin login required.")
    now = datetime.now(timezone.utc)
    _purge_expired(session, now)
    rows = session.execute(
        select(LoginEvent.ip_address, func.count(func.distinct(LoginEvent.user_id)))
        .where(
            LoginEvent.successful.is_(True),
            LoginEvent.event_type == "login",
            LoginEvent.user_id.is_not(None),
            LoginEvent.created_at >= now - LOGIN_RETENTION,
        )
        .group_by(LoginEvent.ip_address)
        .having(func.count(func.distinct(LoginEvent.user_id)) > 1)
    ).all()
    result = []
    for ip_address, account_count in rows:
        emails = session.scalars(
            select(User.email)
            .join(LoginEvent, LoginEvent.user_id == User.id)
            .where(
                LoginEvent.ip_address == ip_address,
                LoginEvent.successful.is_(True),
                LoginEvent.event_type == "login",
                LoginEvent.created_at >= now - LOGIN_RETENTION,
            )
            .distinct()
        ).all()
        result.append(
            {
                "ip_address": ip_address,
                "account_count": account_count,
                "emails": list(emails),
                "review_only": True,
            }
        )
    session.commit()
    return {"items": result}
