# V4 Dashboard

Третий контур запускается отдельно и не затрагивает сервисы на `8000` и `8001`.

## Что это

- отдельный dashboard-контур в [`dashboard_v4/server.py`](D:/PythonProjects/Transcrib/dashboard_v4/server.py)
- отдельный фронт в [`dashboard_v4/static/index.html`](D:/PythonProjects/Transcrib/dashboard_v4/static/index.html)
- источник данных: `Google Sheets CSV`
- для периодического AI-анализа использует `GigaChat`

## Что настроить

1. Скопировать [`dashboard_v4/config.example.json`](D:/PythonProjects/Transcrib/dashboard_v4/config.example.json) в `dashboard_v4/config.json`
2. Заполнить:
   - `spreadsheet_id`
   - `sheet_gid`
   - `settings_gid`
   - `progress_gid`
   - `gigachat_key`
3. При необходимости поменять:
   - `port`
   - `refresh_interval_seconds`
   - `target_score`
   - `title`
   - `subtitle`

## Листы Google Sheets

- `Лист1` — основная таблица
- `Настройки` — `A1` промпт, `B1` мин. длительность, `C1` анализ вкл/выкл, `D1` дата изменения
- `Прогресс_пакет` — `обработано / осталось / ошибок / последний запуск`

## Локальный запуск

```powershell
python dashboard_v4/server.py
```

По умолчанию dashboard будет доступен на:

- [http://127.0.0.1:8765/](http://127.0.0.1:8765/)

## Что уже есть в UI

- `Общая аналитика`
- `Рейтинг менеджеров`
- `Критерии оценки`
- `Транскрипты`
- `Сервис и обращения`
- `Администрирование`

## Отдельность от рабочих контуров

- `8000` — старый проект
- `8001` — второй проект
- `8765` — только dashboard v4

Никакие webhook-и для v4 в этом этапе не подключаются.
