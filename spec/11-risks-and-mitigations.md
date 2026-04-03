# Risks and Mitigations

## R1: Низкая точность vision на локальной модели
- Risk: пропуски/ложные события
- Mitigation:
  - crop по зонам вместо полного кадра
  - строгий JSON контракт
  - правило "лучше пропустить, чем ошибиться"
  - fallback: only high-confidence events

## R2: Медленная обработка кадров
- Risk: задержка > нескольких секунд
- Mitigation:
  - увеличить интервал до 5 сек
  - уменьшить размер кадра
  - batching отключить, single-shot

## R3: YouTube формат/доступность
- Risk: yt-dlp ломается на части ссылок
- Mitigation:
  - версия yt-dlp фиксируется в requirements
  - валидация URL до запуска пайплайна
  - понятные сообщения об ошибках

## R4: Читерство клиента
- Risk: попытка подмены очков
- Mitigation:
  - начисление только на сервере
  - client payload не содержит score fields
  - jwt required for protected actions

## R5: Сложный запуск для рекрутера
- Risk: не поднимется локально
- Mitigation:
  - максимально короткая инструкция
  - preflight script для проверки зависимостей
  - sample video urls для быстрой проверки

