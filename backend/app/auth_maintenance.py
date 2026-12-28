from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from .database import SessionLocal
from .models import AuthToken, LoginEvent


def main() -> None:
    cutoff = datetime.now(timezone.utc)
    with SessionLocal() as session:
        expired_logins = session.execute(
            delete(LoginEvent).where(LoginEvent.created_at < cutoff - timedelta(days=90))
        ).rowcount
        expired_tokens = session.execute(
            delete(AuthToken).where(AuthToken.expires_at < cutoff)
        ).rowcount
        session.commit()
    print(f"Removed {expired_logins or 0} expired login events and {expired_tokens or 0} expired tokens.")


if __name__ == "__main__":
    main()
