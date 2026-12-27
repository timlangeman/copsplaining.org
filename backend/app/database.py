from __future__ import annotations

import ssl
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


connect_args: dict[str, object] = {}
if settings.database_url.startswith("sqlite"):
    connect_args["check_same_thread"] = False
if settings.database_ssl_ca:
    if settings.database_ssl_ca.lstrip().startswith("-----BEGIN CERTIFICATE-----"):
        connect_args["ssl"] = ssl.create_default_context(cadata=settings.database_ssl_ca)
    else:
        connect_args["ssl"] = ssl.create_default_context(cafile=settings.database_ssl_ca)

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    connect_args=connect_args,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()

