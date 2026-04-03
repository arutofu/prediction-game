# AI Contracts

## Purpose

Зафиксировать стабильный формат входов/выходов между приложением и AI-компонентами.

## 1) Discipline Detection Contract

### Input
- image: first frame
- candidate_disciplines: [`dota2`, `football`]
- hints_from_rag: markers by discipline

### Output JSON
```json
{
  "discipline": "dota2",
  "confidence": 0.86,
  "reason": "hero bar and kill feed detected"
}
```

If unknown:
```json
{
  "discipline": "unknown",
  "confidence": 0.21,
  "reason": "no stable markers found"
}
```

## 2) Event Detection Contract

### Input
- image: current frame
- previous_state: object
- discipline: string
- visual_zones: object (from RAG)

### Output JSON
```json
{
  "current_state": {
    "score_left": 1,
    "score_right": 0,
    "video_time_sec": 1380
  },
  "changes": [
    {
      "event_type": "goal",
      "video_time_sec": 1380,
      "description": "score changed 0:0 -> 1:0"
    }
  ]
}
```

## 3) Challenge Generation Contract

### Input
- discipline
- current_state
- templates_from_rag

### Output JSON
```json
{
  "items": [
    {
      "title": "Когда будет следующий гол?",
      "event_type": "goal"
    },
    {
      "title": "Будет ли жёлтая карточка в ближайшие 5 минут?",
      "event_type": "yellow_card"
    }
  ]
}
```

## 4) Scoring Contract

### Input
- event_type
- event_video_time_sec
- submissions[{user_id, eta_seconds, submitted_at}]

### Output JSON
```json
{
  "awards": [
    {
      "user_id": "uuid",
      "delta": 18,
      "explain": "abs_error=7s"
    }
  ]
}
```

## 5) Model Parameters

- Detection tasks: `temperature=0.0..0.1`, `top_p=1.0`
- Generation tasks: `temperature=0.5..0.7`, `top_p=0.9`
- Output mode: strict JSON only

