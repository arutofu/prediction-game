# /spec - AI-Orchestrator Specification Pack

Каталог содержит актуальную спецификацию проекта и фиксирует текущее состояние после последних итераций UI/Backend.

## Содержимое

- `01-product-spec.md` - продуктовые цели и пользовательские сценарии
- `02-system-spec.md` - архитектурные блоки и поток данных
- `03-requirements.md` - функциональные и нефункциональные требования
- `04-acceptance-criteria.md` - критерии приемки
- `05-implementation-plan.md` - этапы реализации и статус
- `06-api-contracts.md` - REST и WebSocket контракты
- `07-data-model.md` - сущности и связи
- `08-lobby-state-machine.md` - инварианты состояния лобби
- `09-ai-contracts.md` - AI-контракты (input/output)
- `10-test-plan.md` - smoke/multiplayer сценарии
- `11-risks-and-mitigations.md` - риски и меры
- `Approach.md` - операционный процесс улучшения качества пайплайна

## Текущий зафиксированный прогресс

- [x] Единое лобби с realtime-синхронизацией и leaderboard
- [x] Серверный скоринг предсказаний и визуальные маркеры таймлайна
- [x] Механизм оспаривания завершенных событий с голосованием игроков
- [x] Полный reset состояния при выходе последнего игрока
- [x] Очистка stream log от шумных pause-tick сообщений
- [x] Исправление проблем кодировки в HUD-сообщениях
- [x] Дообработка anti-hallucination пайплайна (candidate verifier / side FSM / structural gate)

## Как работать со spec

1. Перед изменениями сверяться с `03-requirements.md` и `04-acceptance-criteria.md`.
2. Изменения API и моделей синхронно отражать в `06-api-contracts.md` и `07-data-model.md`.
3. Любую новую AI-логику документировать в `09-ai-contracts.md` и `Approach.md`.
4. После завершения итерации обновлять статус в `05-implementation-plan.md`.
