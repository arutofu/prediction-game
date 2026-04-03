import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.utcnow()


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    nickname: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Lobby(Base):
    __tablename__ = "lobbies"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(128), index=True)
    max_players: Mapped[int] = mapped_column(Integer, default=5)
    status: Mapped[str] = mapped_column(String(32), default="free")
    playback_mode: Mapped[str] = mapped_column(String(16), default="live_locked")
    current_video_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_discipline: Mapped[str | None] = mapped_column(String(32), nullable=True)
    countdown_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    round_start_offset_sec: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class LobbyMember(Base):
    __tablename__ = "lobby_members"
    __table_args__ = (UniqueConstraint("lobby_id", "user_id", name="uq_lobby_membership"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str] = mapped_column(String, ForeignKey("lobbies.id"), index=True)
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), index=True)
    is_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    connection_state: Mapped[str] = mapped_column(String(16), default="offline")
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LobbyState(Base):
    __tablename__ = "lobby_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    status: Mapped[str] = mapped_column(String(32), default="idle")
    current_video_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_discipline: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active_users_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PredictionTemplate(Base):
    __tablename__ = "prediction_templates"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str | None] = mapped_column(String, ForeignKey("lobbies.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    event_type: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PredictionSubmission(Base):
    __tablename__ = "prediction_submissions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str | None] = mapped_column(String, ForeignKey("lobbies.id"), nullable=True, index=True)
    prediction_template_id: Mapped[str] = mapped_column(String, ForeignKey("prediction_templates.id"))
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"))
    eta_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class DetectedEvent(Base):
    __tablename__ = "detected_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str | None] = mapped_column(String, ForeignKey("lobbies.id"), nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    video_time_seconds: Mapped[int] = mapped_column(Integer)
    raw_payload: Mapped[str] = mapped_column(Text, default="{}")
    detected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ScoreLedger(Base):
    __tablename__ = "score_ledger"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str | None] = mapped_column(String, ForeignKey("lobbies.id"), nullable=True, index=True)
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), index=True)
    source_type: Mapped[str] = mapped_column(String(64), default="prediction_resolved")
    source_id: Mapped[str] = mapped_column(String(64))
    delta: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)



class EventDispute(Base):
    __tablename__ = "event_disputes"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    lobby_id: Mapped[str | None] = mapped_column(String, ForeignKey("lobbies.id"), nullable=True, index=True)
    submission_id: Mapped[str] = mapped_column(String, ForeignKey("prediction_submissions.id"), index=True)
    event_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_video_time_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    awarded_delta: Mapped[int] = mapped_column(Integer, default=0)
    proposed_delta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    initiator_user_id: Mapped[str | None] = mapped_column(String, ForeignKey("users.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="open")
    required_votes: Mapped[int] = mapped_column(Integer, default=1)
    votes_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class EventDisputeVote(Base):
    __tablename__ = "event_dispute_votes"
    __table_args__ = (UniqueConstraint("dispute_id", "user_id", name="uq_dispute_vote_user"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    dispute_id: Mapped[str] = mapped_column(String, ForeignKey("event_disputes.id"), index=True)
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), index=True)
    vote_kind: Mapped[str] = mapped_column(String(16), default="confirm")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
