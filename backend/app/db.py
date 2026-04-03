from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def ensure_prediction_submissions_columns() -> None:
    from sqlalchemy import text

    if not settings.database_url.startswith("sqlite"):
        return
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(prediction_submissions)")).fetchall()
        names = {r[1] for r in rows}
        if "meta_json" not in names:
            conn.execute(text("ALTER TABLE prediction_submissions ADD COLUMN meta_json TEXT"))


def ensure_lobby_columns() -> None:
    from sqlalchemy import text

    if not settings.database_url.startswith("sqlite"):
        return

    table_to_column = {
        "prediction_templates": "lobby_id",
        "prediction_submissions": "lobby_id",
        "detected_events": "lobby_id",
        "score_ledger": "lobby_id",
        "event_disputes": "lobby_id",
    }
    with engine.begin() as conn:
        for table_name, column_name in table_to_column.items():
            rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            names = {r[1] for r in rows}
            if column_name not in names:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} TEXT"))

