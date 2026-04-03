"""In-memory feed of recent prediction submissions; updated when events resolve scoring."""

from collections import deque

recent_prediction_feed: deque[dict] = deque(maxlen=200)


def reset_prediction_feed() -> None:
    recent_prediction_feed.clear()


def append_prediction_feed_item(item: dict) -> None:
    recent_prediction_feed.append(item)


def apply_scoring_to_feed(affected: list[dict]) -> None:
    """Merge scoring results into existing feed tiles by submission_id."""
    for row in affected:
        sid = row.get("submission_id")
        if sid is None:
            continue
        sid_key = str(sid)
        delta = int(row.get("delta", 0))
        for feed_item in recent_prediction_feed:
            if str(feed_item.get("submission_id")) == sid_key:
                feed_item["points_awarded"] = delta
                feed_item["event_time_seconds"] = row.get("event_video_time_seconds")
                feed_item["abs_error_seconds"] = row.get("abs_error")
                feed_item["event_confidence"] = row.get("event_confidence")
                feed_item["event_tier"] = row.get("event_tier")
                feed_item["event_window_sec"] = row.get("event_window_sec")
                feed_item["within_event_window"] = row.get("within_event_window")
                feed_item["resolution_status"] = "hit" if delta > 0 else "miss"
