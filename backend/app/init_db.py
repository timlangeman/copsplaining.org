from . import models  # noqa: F401
from .database import Base, engine


def main() -> None:
    Base.metadata.create_all(bind=engine)
    print("Database tables are ready.")


if __name__ == "__main__":
    main()

