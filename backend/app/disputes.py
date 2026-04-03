import math
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from .db import engine
from .models import EventDispute, EventDisputeVote, PredictionSubmission, PredictionTemplate, User
from .services import get_or_create_lobby


_ALLOWED_DELTAS = {0, 5, 10, 15}


def ensure_dispute_schema() -> None:
    """Create/upgrade dispute tables in sqlite without migrations."""
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS event_disputes (
                    id TEXT PRIMARY KEY,
                    submission_id TEXT,
                    event_type TEXT,
                    event_video_time_seconds INTEGER,
                    awarded_delta INTEGER DEFAULT 0,
                    proposed_delta INTEGER,
                    initiator_user_id TEXT,
                    status TEXT DEFAULT 'open',
                    required_votes INTEGER DEFAULT 1,
                    votes_count INTEGER DEFAULT 0,
                    created_at TEXT,
                    resolved_at TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS event_dispute_votes (
                    id TEXT PRIMARY KEY,
                    dispute_id TEXT,
                    user_id TEXT,
                    vote_kind TEXT DEFAULT 'confirm',
                    created_at TEXT,
                    CONSTRAINT uq_dispute_vote_user UNIQUE(dispute_id, user_id)
                )
                """
            )
        )
        # Best-effort additive upgrades.
        for ddl in (
            "ALTER TABLE event_disputes ADD COLUMN proposed_delta INTEGER",
            "ALTER TABLE event_disputes ADD COLUMN initiator_user_id TEXT",
            "ALTER TABLE event_dispute_votes ADD COLUMN vote_kind TEXT DEFAULT 'confirm'",
        ):
            try:
                conn.execute(text(ddl))
            except Exception:
                pass


def _required_peer_votes(active_users: int) -> int:
    peers = max(1, active_users - 1)
    if peers <= 1:
        return 1
    return max(1, int(math.ceil(peers * 0.6)))


def _serialize_dispute(db: Session, d: EventDispute, viewer_user_id: str) -> dict:
    sub = db.get(PredictionSubmission, d.submission_id)
    tpl = db.get(PredictionTemplate, sub.prediction_template_id) if sub else None
    owner = db.get(User, sub.user_id) if sub else None

    my_vote = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == d.id)
        .filter(EventDisputeVote.user_id == viewer_user_id)
        .first()
    )

    confirms = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == d.id)
        .filter(EventDisputeVote.vote_kind == "confirm")
        .count()
    )
    rejects = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == d.id)
        .filter(EventDisputeVote.vote_kind == "reject")
        .count()
    )

    return {
        "dispute_id": d.id,
        "submission_id": d.submission_id,
        "prediction_title": tpl.title if tpl else "Prediction",
        "nickname": owner.nickname if owner else "?",
        "status": d.status,
        "awarded_delta": int(d.awarded_delta or 0),
        "proposed_delta": d.proposed_delta,
        "event_type": d.event_type,
        "event_video_time_seconds": d.event_video_time_seconds,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "initiator_user_id": d.initiator_user_id,
        "is_initiator": str(d.initiator_user_id or "") == str(viewer_user_id),
        "my_vote": my_vote.vote_kind if my_vote else None,
        "confirm_votes": int(confirms),
        "reject_votes": int(rejects),
        "required_votes": int(d.required_votes),
    }


def latest_dispute_by_submission_ids(db: Session, submission_ids: list[str]) -> dict[str, EventDispute]:
    """One row per submission_id (newest created_at)."""
    ids = [str(x) for x in submission_ids if x]
    if not ids:
        return {}
    rows = db.query(EventDispute).filter(EventDispute.submission_id.in_(ids)).all()
    best: dict[str, EventDispute] = {}
    for d in rows:
        sid = str(d.submission_id)
        prev = best.get(sid)
        if prev is None:
            best[sid] = d
            continue
        if d.created_at and prev.created_at:
            if d.created_at > prev.created_at:
                best[sid] = d
        elif d.created_at and not prev.created_at:
            best[sid] = d
    return best


def enrich_feed_items_with_dispute_info(db: Session, items: list[dict]) -> None:
    """Attach dispute_status / dispute_id to prediction feed dicts (mutates in place)."""
    sids = [str(i.get("submission_id") or "") for i in items if i.get("submission_id")]
    by_sub = latest_dispute_by_submission_ids(db, sids)
    for item in items:
        sid = str(item.get("submission_id") or "")
        d = by_sub.get(sid)
        if d is None:
            item.pop("dispute_status", None)
            item.pop("dispute_id", None)
            continue
        item["dispute_status"] = str(d.status)
        item["dispute_id"] = str(d.id)


def list_recent_disputes(db: Session, viewer_user_id: str, limit: int = 30) -> list[dict]:
    rows = (
        db.query(EventDispute)
        .order_by(EventDispute.created_at.desc())
        .limit(limit)
        .all()
    )
    return [_serialize_dispute(db, d, viewer_user_id) for d in rows]


def open_submission_dispute(db: Session, submission_id: str, user_id: str, event_video_time_seconds: int | None = None, awarded_delta: int | None = None) -> dict:
    sub = db.get(PredictionSubmission, submission_id)
    if not sub:
        raise ValueError("submission_not_found")
    if sub.status != "resolved":
        raise ValueError("submission_not_final")

    existing = (
        db.query(EventDispute)
        .filter(EventDispute.submission_id == submission_id)
        .order_by(EventDispute.created_at.desc())
        .first()
    )
    if existing is not None:
        if existing.status in ("open", "voting"):
            return _serialize_dispute(db, existing, user_id)
        raise ValueError("dispute_already_exists")

    lobby = get_or_create_lobby(db)
    need = _required_peer_votes(max(1, int(lobby.active_users_count or 0)))

    base_award = int(awarded_delta) if awarded_delta is not None else 0
    d = EventDispute(
        submission_id=submission_id,
        event_type=None,
        event_video_time_seconds=event_video_time_seconds,
        awarded_delta=base_award,
        proposed_delta=None,
        initiator_user_id=user_id,
        status="open",
        required_votes=need,
        votes_count=0,
    )
    db.add(d)
    db.commit()
    db.refresh(d)
    return _serialize_dispute(db, d, user_id)


def choose_dispute_outcome(db: Session, dispute_id: str, user_id: str, proposed_delta: int) -> dict:
    if proposed_delta not in _ALLOWED_DELTAS:
        raise ValueError("invalid_delta")

    d = db.get(EventDispute, dispute_id)
    if not d:
        raise ValueError("dispute_not_found")
    if d.status not in ("open", "voting"):
        raise ValueError("dispute_closed")
    if str(d.initiator_user_id or "") != str(user_id):
        raise ValueError("forbidden")

    d.proposed_delta = int(proposed_delta)
    d.status = "voting"
    db.commit()
    db.refresh(d)
    return _serialize_dispute(db, d, user_id)


def vote_dispute(db: Session, dispute_id: str, user_id: str, decision: str) -> dict:
    if decision not in ("confirm", "reject"):
        raise ValueError("invalid_decision")

    d = db.get(EventDispute, dispute_id)
    if not d:
        raise ValueError("dispute_not_found")
    if d.status != "voting":
        raise ValueError("dispute_not_voting")
    if str(d.initiator_user_id or "") == str(user_id):
        raise ValueError("initiator_cannot_vote")

    row = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == dispute_id)
        .filter(EventDisputeVote.user_id == user_id)
        .first()
    )
    if row is None:
        row = EventDisputeVote(dispute_id=dispute_id, user_id=user_id, vote_kind=decision)
        db.add(row)
    else:
        row.vote_kind = decision

    db.flush()

    confirms = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == dispute_id)
        .filter(EventDisputeVote.vote_kind == "confirm")
        .count()
    )
    rejects = (
        db.query(EventDisputeVote)
        .filter(EventDisputeVote.dispute_id == dispute_id)
        .filter(EventDisputeVote.vote_kind == "reject")
        .count()
    )

    d.votes_count = int(confirms)
    if confirms >= int(d.required_votes):
        d.status = "confirmed"
        d.resolved_at = datetime.now(timezone.utc)
    elif rejects >= int(d.required_votes):
        d.status = "rejected"
        d.resolved_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(d)
    return _serialize_dispute(db, d, user_id)
