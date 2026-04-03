# API Contracts

## Base

- REST base: `/api/v1`
- Auth: `Authorization: Bearer <jwt>`
- Content-Type: `application/json`

## REST Endpoints

### POST `/auth/register`
Регистрация пользователя.

Request:
```json
{
  "nickname": "player1",
  "password": "secret123"
}
```

Response `201`:
```json
{
  "user_id": "uuid",
  "nickname": "player1"
}
```

Errors:
- `409`: nickname already exists
- `400`: invalid payload

### POST `/auth/login`
Вход и получение JWT.

Request:
```json
{
  "nickname": "player1",
  "password": "secret123"
}
```

Response `200`:
```json
{
  "access_token": "jwt-token",
  "token_type": "bearer",
  "user": {
    "user_id": "uuid",
    "nickname": "player1"
  }
}
```

### GET `/lobby/state`
Получить текущее состояние единственного лобби.

Response `200`:
```json
{
  "status": "idle",
  "active_users": 2,
  "video_url": "https://youtube.com/...",
  "discipline": "dota2",
  "leaderboard_top10": [
    { "rank": 1, "nickname": "p1", "score": 120 }
  ]
}
```

### POST `/lobby/video`
Установить или сменить видео в лобби.

Request:
```json
{
  "video_url": "https://www.youtube.com/watch?v=..."
}
```

Response `202`:
```json
{
  "message": "Video validation started"
}
```

Behavior:
- аннулировать незавершённые предсказания
- сохранить накопленные очки
- запустить валидацию и определение дисциплины

### GET `/predictions/active`
Получить текущий набор активных предсказаний.

Response `200`:
```json
{
  "discipline": "football",
  "items": [
    { "prediction_id": "uuid", "title": "Когда будет следующий гол?" }
  ]
}
```

### POST `/predictions/submit`
Отправить предсказание игрока.

Request:
```json
{
  "prediction_id": "uuid",
  "eta_seconds": 90
}
```

Response `201`:
```json
{
  "submission_id": "uuid",
  "accepted": true
}
```

### GET `/leaderboard/top10`
Получить Top 10.

Response `200`:
```json
{
  "items": [
    { "rank": 1, "nickname": "p1", "score": 120 }
  ],
  "updated_at": "2026-03-24T12:00:00Z"
}
```

## WebSocket Contracts

Endpoint: `/ws/lobby?token=<jwt>`

### Server -> Client events

`lobby_state_updated`
```json
{
  "type": "lobby_state_updated",
  "payload": {
    "status": "active",
    "video_url": "https://youtube.com/...",
    "discipline": "dota2"
  }
}
```

`discipline_detected`
```json
{
  "type": "discipline_detected",
  "payload": {
    "discipline": "football",
    "confidence": 0.81
  }
}
```

`discipline_detection_failed`
```json
{
  "type": "discipline_detection_failed",
  "payload": {
    "reason": "hud_or_scoreboard_not_found"
  }
}
```

`predictions_published`
```json
{
  "type": "predictions_published",
  "payload": {
    "items": [
      { "prediction_id": "uuid", "title": "Когда будет следующий гол?" }
    ]
  }
}
```

`event_detected`
```json
{
  "type": "event_detected",
  "payload": {
    "event_id": "uuid",
    "event_type": "goal",
    "video_time_sec": 1320
  }
}
```

`score_updated`
```json
{
  "type": "score_updated",
  "payload": {
    "user_id": "uuid",
    "delta": 18,
    "total": 73
  }
}
```

`leaderboard_updated`
```json
{
  "type": "leaderboard_updated",
  "payload": {
    "top10": [
      { "rank": 1, "nickname": "p1", "score": 120 }
    ]
  }
}
```

