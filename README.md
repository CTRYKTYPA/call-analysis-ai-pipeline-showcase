# Call Analysis Webhook Service

Sanitized public copy of a real commercial implementation: production secrets,
customer credentials, private history, raw recordings, local state, logs and
deployment-specific data were removed.

What to look at architecturally:

- `app/api.py` - webhook/API boundary.
- `app/services/processor.py` - orchestration of the processing pipeline.
- `app/integrations/` - isolated external API clients.
- `app/sinks/` - pluggable output sinks, including Google Sheets.
- `tests/` - unit and integration-style tests around pipeline behavior.

Python-сервис для анализа звонков фитнес-клуба:

- принимает webhook OnlinePBX;
- скачивает запись звонка по API;
- транскрибирует через SaluteSpeech;
- анализирует через GigaChat;
- пишет результат в структуру Google Sheets заказчика;
- умеет пакетно обработать период из OnlinePBX;
- умеет прогнать локальные MP3 для приемочного теста.

## Быстрый запуск локально

```powershell
python -m pip install -e ".[dev]"
copy .env.example .env
```

Заполнить `.env`, `config/managers.json`, `prompt.txt`.

Проверка API:

```powershell
python -m uvicorn app.api:app --host 0.0.0.0 --port 8000
```

Webhook URL для OnlinePBX после деплоя:

```text
http://SERVER_IP:8000/webhooks/onlinepbx
```

## Пакетная обработка OnlinePBX

```powershell
python analyzer.py --from 2026-03-01 --to 2026-03-31
```

## Проверка на локальных MP3

Файлы должны называться так:

```text
2026-04-21_[19_02_19]_79852768580_106.mp3
```

Запуск:

```powershell
python analyzer.py --recordings "C:\Users\qwerty\Downloads"
```

## Важно по секретам

Ключи OnlinePBX, SaluteSpeech и GigaChat хранятся только в `.env`. Файл `.env` не коммитится.
