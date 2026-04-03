# Learning Dataset (for AI pipeline calibration)

Этот файл — ground truth для локального обучения и валидации AI/CV пайплайна.

Цель раздела `learning`:
- быстро калибровать извлечение таймера и счёта,
- сравнивать фактический output с эталоном,
- снижать hallucination/false-positive через deterministic checks.

Как использовать:
1. Добавить скриншот в `learning/screenshots/dota2/{N}.png`.
2. Добавить блок `screenshot N` с `expected time` и `expected deathsCount`.
3. Перезапустить backend, чтобы обновились шаблоны/калибровка.
4. Сверить stream log с эталоном.

Правила разметки:
- `expected time` — строго игровой HUD-таймер.
- `expected deathsCount` — левый/правый счёт убийств с верхней панели.
- Все значения должны соответствовать конкретному кадру без интерполяции.

## Dota2 /screenshots/dota2

- screenshot 1{
    expected time: 3:44;
    expected deathsCount: 1:0;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 2{
    expected time: 5:44;
    expected deathsCount: 1:0;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 3{
    expected time: 6:34;
    expected deathsCount: 1:1;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 4{
    expected time: 9:19;
    expected deathsCount: 1:3;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 5{
    expected time: 13:04;
    expected deathsCount: 2:7;
    expected deadPlayers: 3;
    expected teamWipe: no;
}
- screenshot 6{
    expected time: 18:41;
    expected deathsCount: 9:12;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 7{
    expected time: 22:36;
    expected deathsCount: 11:14;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 8{
    expected time: 26:31;
    expected deathsCount: 16:23;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 9{
    expected time: 33:59;
    expected deathsCount: 33:31;
    expected deadPlayers: 5;
    expected teamWipe: no;
}
- screenshot 10{
    expected time: 20:17;
    expected deathsCount: 22:28;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 11{
    expected time: 40:59;
    expected deathsCount: 23:26;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 12{
    expected time: 41:05;
    expected deathsCount: 23:26;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 13{
    expected time: 41:16;
    expected deathsCount: 25:26;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 14{
    expected time: 12:53;
    expected deathsCount: 1:2;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 15{
    expected time: 45:20;
    expected deathsCount: 20:16;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 16{
    expected time: 50:42;
    expected deathsCount: 18:28;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 17{
    expected time: 21:30;
    expected deathsCount: 21:30;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 18{
    expected time: 18:14;
    expected deathsCount: 34:54;
    expected deadPlayers: 3;
    expected teamWipe: no;
}
- screenshot 19{
    expected time: 30:06;
    expected deathsCount: 3:7;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 20{
    expected time: 7:20;
    expected deathsCount: 5:7;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 21{
    expected time: 20:39;
    expected deathsCount: 6:16;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 22{
    expected time: 21:13;
    expected deathsCount: 9:18;
    expected deadPlayers: 4;
    expected teamWipe: no;
}
- screenshot 23{
    expected time: 34:44;
    expected deathsCount: 14:23;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 24{
    expected time: 35:09;
    expected deathsCount: 18:24;
    expected deadPlayers: 3;
    expected teamWipe: no;
}
- screenshot 25{
    expected time: 28:16;
    expected deathsCount: 2:2;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 26{
    expected time: 50:05;
    expected deathsCount: 16:15;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 27{
    expected time: 46:17;
    expected deathsCount: 9:22;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 28{
    expected time: 27:53;
    expected deathsCount: 6:8;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 29{
    expected time: 25:52;
    expected deathsCount: 3:5;
    expected deadPlayers: 1;
    expected teamWipe: no;
}
- screenshot 30{
    expected time: 26:17;
    expected deathsCount: 5:9;
    expected deadPlayers: 7;
    expected teamWipe: yes;
}
- screenshot 31{
    expected time: 13:21;
    expected deathsCount: 5:8;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 32{
    expected time: 36:06;
    expected deathsCount: 10:10;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 33{
    expected time: 21:30;
    expected deathsCount: 15:12;
    expected deadPlayers: 2;
    expected teamWipe: no;
}
- screenshot 34{
    expected time: 15:22;
    expected deathsCount: 3:8;
    expected deadPlayers: 0;
    expected teamWipe: no;
}
- screenshot 35{
    expected time: 7:37;
    expected deathsCount: 7:8;
    expected deadPlayers: 3;
    expected teamWipe: no;
}

## Dota2 ../local_video/video_dota2.mp4. Допускается погрешность в определении времени в 1 секунду. Склейки видео на 00:34-00:34, 01:01-01:02, 01:59-02:00, 02:40-02:42, 03:02-03:03, 03:47-03:48 не считать валидным изменением score.

- videoTime 00:08{
    expected time: 41:07;
    expected deathsCount: 24:26;
    expected deadPlayers: 1;
}
- videoTime 00:14{
    expected time: 41:13;
    expected deathsCount: 25:26;
    expected deadPlayers: 2;
}
- videoTime 00:18{
    expected time: 41:17;
    expected deathsCount: 25:27;
    expected deadPlayers: 3;
}
- videoTime 00:21{
    expected time: 41:20;
    expected deathsCount: 25:28;
    expected deadPlayers: 4;
}
- videoTime 00:22{
    expected time: 41:22;
    expected deathsCount: 25:29;
    expected deadPlayers: 5;
}
- videoTime 00:27{
    expected time: 41:27;
    expected deathsCount: 25:30;
    expected deadPlayers: 6;
}
- videoTime 00:31{
    expected time: 41:30;
    expected deathsCount: 25:31;
    expected deadPlayers: 7;
}
- videoTime 01:27{
    expected time: 45:07;
    expected deathsCount: 18:15;
    expected deadPlayers: 1;
}
- videoTime 01:32{
    expected time: 45:12;
    expected deathsCount: 19:15;
    expected deadPlayers: 2;
}
- videoTime 01:36{
    expected time: 45:16;
    expected deathsCount: 19:16;
    expected deadPlayers: 1;
}
- videoTime 01:38{
    expected time: 45:17;
    expected deathsCount: 20:16;
    expected deadPlayers: 2;
}
- videoTime 01:45{
    expected time: 45:24;
    expected deathsCount: 21:16;
    expected deadPlayers: 3;
}
- videoTime 02:11{
    expected time: 50:47;
    expected deathsCount: 18:28;
    expected deadPlayers: 1;
}
- videoTime 02:12{
    expected time: 50:48;
    expected deathsCount: 19:28;
    expected deadPlayers: 1;
}
- videoTime 02:16{
    expected time: 50:53;
    expected deathsCount: 20:29;
    expected deadPlayers: 1;
}
- videoTime 02:17{
    expected time: 50:54;
    expected deathsCount: 21:29;
    expected deadPlayers: 2;
}
- videoTime 02:20{
    expected time: 50:57;
    expected deathsCount: 21:30;
    expected deadPlayers: 2;
}
- videoTime 02:31{
    expected time: 51:07;
    expected deathsCount: 21:31;
    expected deadPlayers: 3;
}
- videoTime 02:47{
    expected time: 34:41;
    expected deathsCount: 16:14;
    expected deadPlayers: 1;
}
- videoTime 02:48{
    expected time: 34:42;
    expected deathsCount: 17:14;
    expected deadPlayers: 2;
}
- videoTime 03:00{
    expected time: 34:53;
    expected deathsCount: 18:14;
    expected deadPlayers: 3;
}
- videoTime 03:10{
    expected time: 40:24;
    expected deathsCount: 28:12;
    expected deadPlayers: 2;
}
- videoTime 03:17{
    expected time: 40:30;
    expected deathsCount: 28:13;
    expected deadPlayers: 2;
}
- videoTime 03:19{
    expected time: 40:32;
    expected deathsCount: 28:14;
    expected deadPlayers: 3;
}
- videoTime 03:30{
    expected time: 40:43;
    expected deathsCount: 28:15;
    expected deadPlayers: 4;
}
- videoTime 03:31{
    expected time: 40:44;
    expected deathsCount: 28:15;
    expected deadPlayers: 5;
}
- videoTime 03:38{
    expected time: 40:51;
    expected deathsCount: 28:16;
    expected deadPlayers: 5;
}
- videoTime 04:03{
    expected time: 41:17;
    expected deathsCount: 23:27;
    expected deadPlayers: 1;
}