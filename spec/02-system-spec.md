# System Specification

## 1. Технологии

- Frontend: Next.js + TypeScript
- Backend: FastAPI + Python
- AI runtime: Ollama (локально)
- Vision model: LLaVA 1.6 7B (или аналог)
- Text model: Llama 3.2 3B (или аналог)
- LLM orchestration: LangChain
- Agent orchestration: CrewAI + LangGraph
- RAG: ChromaDB
- DB: SQLite
- Video processing: yt-dlp + ffmpeg
- Realtime: WebSocket

## 2. Основные сервисы

1. Auth Service
2. Lobby Service
3. Video Validation Service
4. Discipline Detection Service
5. Event Detection Pipeline (LangGraph)
6. Challenge Generator Service
7. Scoring Service
8. Leaderboard Service

## 3. Агентная модель (CrewAI)

- ValidatorAgent: проверяет URL и доступность видео
- DisciplineDetectorAgent: определяет дисциплину по первому кадру + RAG
- EventDetectorAgent: анализирует кадры, извлекает изменения
- ChallengeGeneratorAgent: генерирует список предсказаний
- ScorerAgent: рассчитывает очки и обновляет рейтинг

## 4. Состояния лобби

- `idle`: видео не установлено
- `active`: идёт анализ видео и приём предсказаний
- `paused`: временная остановка обработки (ошибка/нет игроков)
- `stopped`: лобби пустое, мониторинг выключен

## 5. Ключевые правила состояния

- Смена видео:
  - сохраняет накопленные очки
  - аннулирует незавершённые предсказания
  - перезапускает пайплайн анализа
- Выход игрока:
  - очки игрока сохраняются
  - его незавершённые предсказания живут, пока есть хотя бы 1 активный игрок
- Выход всех игроков:
  - состояние фиксируется в БД
  - пайплайн анализа останавливается

