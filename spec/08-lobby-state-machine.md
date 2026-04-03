# Lobby State Machine

## States

- `idle`: видео не установлено
- `active`: видео установлено, пайплайн работает
- `paused`: временная остановка (техническая ошибка)
- `stopped`: нет игроков, пайплайн выключен

## Transitions

1. `idle -> active`
   - Trigger: пользователь установил валидное видео, дисциплина определена
2. `active -> active`
   - Trigger: смена видео на валидное
   - Action: отменить pending предсказания, сохранить очки
3. `active -> paused`
   - Trigger: сбой обработки видео/AI
4. `paused -> active`
   - Trigger: восстановление обработки
5. `active -> stopped`
   - Trigger: active_users_count = 0
6. `stopped -> idle`
   - Trigger: первый пользователь вернулся

## Invariants

- Очки никогда не сбрасываются при смене видео
- Pending предсказания всегда отменяются при смене видео
- Начисление очков только через серверную логику
- Одновременно активен только один `video_session` в лобби

