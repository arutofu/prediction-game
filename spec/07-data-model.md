# Data Model

## ER Overview

- `users`
- `lobby_state` (single row)
- `video_sessions`
- `prediction_templates`
- `prediction_submissions`
- `detected_events`
- `score_ledger`

## Tables

### users
- `id` (uuid, pk)
- `nickname` (text, unique, not null)
- `password_hash` (text, not null)
- `created_at` (timestamp)

### lobby_state
- `id` (integer, pk, always = 1)
- `status` (text: idle|active|paused|stopped)
- `current_video_url` (text, nullable)
- `current_discipline` (text, nullable)
- `active_users_count` (integer)
- `updated_at` (timestamp)

### video_sessions
- `id` (uuid, pk)
- `video_url` (text, not null)
- `discipline` (text, nullable)
- `status` (text: validating|active|failed|ended)
- `started_by_user_id` (uuid, fk users.id)
- `started_at` (timestamp)
- `ended_at` (timestamp, nullable)

### prediction_templates
- `id` (uuid, pk)
- `video_session_id` (uuid, fk video_sessions.id)
- `title` (text)
- `event_type` (text)
- `created_at` (timestamp)
- `is_active` (boolean)

### prediction_submissions
- `id` (uuid, pk)
- `prediction_template_id` (uuid, fk prediction_templates.id)
- `user_id` (uuid, fk users.id)
- `eta_seconds` (integer)
- `submitted_at` (timestamp)
- `status` (text: pending|resolved|canceled)
- `resolved_event_id` (uuid, fk detected_events.id, nullable)

### detected_events
- `id` (uuid, pk)
- `video_session_id` (uuid, fk video_sessions.id)
- `event_type` (text)
- `video_time_seconds` (integer)
- `raw_payload` (json/text)
- `detected_at` (timestamp)

### score_ledger
- `id` (uuid, pk)
- `user_id` (uuid, fk users.id)
- `source_type` (text: prediction_resolved|manual_adjustment)
- `source_id` (uuid)
- `delta` (integer)
- `created_at` (timestamp)

## Derived Views

### leaderboard_top10
`SUM(score_ledger.delta)` grouped by `user_id`, ordered desc, limit 10.

