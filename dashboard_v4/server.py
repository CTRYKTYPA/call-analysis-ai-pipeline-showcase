#!/usr/bin/env python3
"""
Локальный сервер дашборда РОПа.

Маршруты:
- /                  -> dashboard_v4/static/index.html
- /api/data          -> CSV листа с аналитикой
- /api/meta          -> метаданные дашборда
- /api/admin         -> данные листов Настройки и Прогресс_пакет
- /api/analyze       -> периодический ИИ-анализ через GigaChat
- /api/analyze-call  -> анализ одного звонка по транскрипту
"""

import csv
import http.server
import io
import json
import os
from pathlib import Path
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import warnings

warnings.filterwarnings('ignore', message='Unverified HTTPS request')

# ── CONFIG ────────────────────────────────────────────────────────────────────
DIR = Path(__file__).resolve().parent
STATIC_DIR = DIR / "static"
CFG_PATH = DIR / "config.json"

DEFAULT_CONFIG = {
    "title": "Client Fitness",
    "subtitle": "Operations Dashboard",
    "spreadsheet_id": "",
    "sheet_gid": "0",
    "settings_gid": "",
    "progress_gid": "",
    "sheet_csv_url": "",
    "settings_csv_url": "",
    "progress_csv_url": "",
    "settings_edit_url": "",
    "port": 8765,
    "refresh_interval_seconds": 300,
    "target_score": 7.0,
    "min_client_words": 10,
    "gigachat_key": "",
    "gigachat_scope": "GIGACHAT_API_B2B",
    "gigachat_model": "GigaChat",
}


def _env_override(name: str, fallback: str = "") -> str:
    return os.getenv(f"CALL_ANALYZER_DASHBOARD_{name}", fallback)


def load_config() -> dict[str, object]:
    cfg = dict(DEFAULT_CONFIG)
    if CFG_PATH.exists():
        with CFG_PATH.open(encoding="utf-8") as f:
            cfg.update(json.load(f))

    overrides = {
        "title": _env_override("TITLE"),
        "subtitle": _env_override("SUBTITLE"),
        "spreadsheet_id": _env_override("SPREADSHEET_ID"),
        "sheet_gid": _env_override("SHEET_GID"),
        "settings_gid": _env_override("SETTINGS_GID"),
        "progress_gid": _env_override("PROGRESS_GID"),
        "sheet_csv_url": _env_override("SHEET_CSV_URL"),
        "settings_csv_url": _env_override("SETTINGS_CSV_URL"),
        "progress_csv_url": _env_override("PROGRESS_CSV_URL"),
        "settings_edit_url": _env_override("SETTINGS_EDIT_URL"),
        "min_client_words": _env_override("MIN_CLIENT_WORDS"),
        "gigachat_key": _env_override("GIGACHAT_KEY"),
        "gigachat_scope": _env_override("GIGACHAT_SCOPE"),
        "gigachat_model": _env_override("GIGACHAT_MODEL"),
    }
    for key, value in overrides.items():
        if value:
            cfg[key] = value

    port_override = _env_override("PORT")
    if port_override:
        cfg["port"] = int(port_override)

    refresh_override = _env_override("REFRESH_INTERVAL_SECONDS")
    if refresh_override:
        cfg["refresh_interval_seconds"] = int(refresh_override)

    target_override = _env_override("TARGET_SCORE")
    if target_override:
        cfg["target_score"] = float(target_override)

    min_client_words_override = _env_override("MIN_CLIENT_WORDS")
    if min_client_words_override:
        cfg["min_client_words"] = int(min_client_words_override)

    if not cfg.get("settings_edit_url") and cfg.get("spreadsheet_id"):
        cfg["settings_edit_url"] = (
            f"https://docs.google.com/spreadsheets/d/{cfg['spreadsheet_id']}/edit#gid={cfg.get('settings_gid') or '0'}"
        )
    return cfg


def build_sheet_csv_url(spreadsheet_id: str, gid: str | int) -> str:
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=csv&gid={gid}"


def get_sheet_csv_url(kind: str = "main", cfg: dict[str, object] | None = None) -> str:
    cfg = cfg or load_config()
    spreadsheet_id = str(cfg.get("spreadsheet_id") or "").strip()
    url_keys = {
        "main": ("sheet_csv_url", "sheet_gid"),
        "settings": ("settings_csv_url", "settings_gid"),
        "progress": ("progress_csv_url", "progress_gid"),
    }
    url_key, gid_key = url_keys[kind]
    direct_url = str(cfg.get(url_key) or "").strip()
    if direct_url:
        return direct_url
    gid = str(cfg.get(gid_key) or "").strip()
    if spreadsheet_id and gid:
        return build_sheet_csv_url(spreadsheet_id, gid)
    return ""


def _http_get_text(url: str) -> str:
    if not url:
        return ""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, context=ctx, timeout=20) as r:
        return r.read().decode("utf-8")


def parse_sheet_rows(csv_text: str) -> list[list[str]]:
    if not csv_text.strip():
        return []
    return [row for row in csv.reader(io.StringIO(csv_text))]


def load_admin_payload(cfg: dict[str, object] | None = None) -> dict[str, object]:
    cfg = cfg or load_config()
    payload: dict[str, object] = {
        "prompt": "",
        "min_duration_seconds": "",
        "analysis_enabled": "",
        "prompt_changed_at": "",
        "min_client_words": int(cfg.get("min_client_words") or DEFAULT_CONFIG["min_client_words"]),
        "progress": {
            "processed": "",
            "remaining": "",
            "errors": "",
            "started_at": "",
        },
        "settings_edit_url": str(cfg.get("settings_edit_url") or ""),
    }

    settings_rows = parse_sheet_rows(_http_get_text(get_sheet_csv_url("settings", cfg)))
    if settings_rows:
        row = settings_rows[0]
        payload["prompt"] = row[0] if len(row) > 0 else ""
        payload["min_duration_seconds"] = row[1] if len(row) > 1 else ""
        payload["analysis_enabled"] = row[2] if len(row) > 2 else ""
        payload["prompt_changed_at"] = row[3] if len(row) > 3 else ""

    progress_rows = parse_sheet_rows(_http_get_text(get_sheet_csv_url("progress", cfg)))
    if len(progress_rows) >= 2:
        row = progress_rows[1]
        payload["progress"] = {
            "processed": row[0] if len(row) > 0 else "",
            "remaining": row[1] if len(row) > 1 else "",
            "errors": row[2] if len(row) > 2 else "",
            "started_at": row[3] if len(row) > 3 else "",
        }

    return payload


def build_meta_payload(cfg: dict[str, object] | None = None) -> dict[str, object]:
    cfg = cfg or load_config()
    return {
        "title": str(cfg.get("title") or DEFAULT_CONFIG["title"]),
        "subtitle": str(cfg.get("subtitle") or DEFAULT_CONFIG["subtitle"]),
        "target_score": float(cfg.get("target_score") or DEFAULT_CONFIG["target_score"]),
        "refresh_interval_seconds": int(
            cfg.get("refresh_interval_seconds") or DEFAULT_CONFIG["refresh_interval_seconds"]
        ),
        "min_client_words": int(cfg.get("min_client_words") or DEFAULT_CONFIG["min_client_words"]),
        "settings_edit_url": str(cfg.get("settings_edit_url") or ""),
    }

# ── GIGACHAT ──────────────────────────────────────────────────────────────────
_gc_token = None
_gc_token_expires = 0

def gigachat_get_token(key, scope='GIGACHAT_API_B2B'):
    global _gc_token, _gc_token_expires
    if _gc_token and time.time() < _gc_token_expires:
        print(f'  🔑 Токен из кэша (истекает через {int(_gc_token_expires - time.time())} сек)')
        return _gc_token

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    body = f'scope={scope}'.encode()
    req = urllib.request.Request(
        'https://ngw.devices.sberbank.ru:9443/api/v2/oauth',
        data=body,
        headers={
            'Authorization': f'Basic {key}',
            'RqUID': str(uuid.uuid4()),
            'Content-Type': 'application/x-www-form-urlencoded',
        },
        method='POST'
    )
    print(f'  🔑 Запрос токена GigaChat (scope={scope})...')
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
            data = json.loads(r.read())
        print(f'  ✅ Токен получен')
    except urllib.error.HTTPError as e:
        body_err = e.read().decode('utf-8', errors='replace')
        print(f'  ❌ Ошибка получения токена HTTP {e.code}: {body_err[:500]}')
        raise Exception(f'Ошибка авторизации GigaChat (HTTP {e.code}): {body_err[:200]}')
    except Exception as e:
        print(f'  ❌ Ошибка соединения с сервером токенов: {e}')
        raise

    _gc_token = data['access_token']
    # expires_at приходит в миллисекундах Unix timestamp
    expires_at = data.get('expires_at', 0)
    if expires_at > 1e12:
        _gc_token_expires = expires_at / 1000 - 60
    else:
        _gc_token_expires = time.time() + 1740  # 29 минут
    return _gc_token


def gigachat_chat(key, scope, model, messages):
    token = gigachat_get_token(key, scope)

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    # GigaChat не всегда поддерживает role=system — объединяем в user
    merged = []
    system_text = ''
    for m in messages:
        if m['role'] == 'system':
            system_text = m['content']
        else:
            if system_text:
                merged.append({'role': 'user', 'content': system_text + '\n\n' + m['content']})
                system_text = ''
            else:
                merged.append(m)
    if not merged:
        merged = messages  # fallback

    payload = json.dumps({
        'model': model,
        'messages': merged,
        'temperature': 0.4,
        'max_tokens': 2000,
        'stream': False,
    }).encode('utf-8')

    req = urllib.request.Request(
        'https://gigachat.devices.sberbank.ru/api/v1/chat/completions',
        data=payload,
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
        },
        method='POST'
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
            data = json.loads(r.read())
        return data['choices'][0]['message']['content']
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', errors='replace')
        print(f'  ❌ GigaChat HTTP {e.code}: {body[:500]}')
        raise Exception(f'GigaChat {e.code}: {body[:300]}')


# ── DATA HELPERS ──────────────────────────────────────────────────────────────
SCORE_COLS = [
    'ПРИВЕТСТВИЕ', 'ПОТРЕБНОСТЬ', 'ПРЕЗЕНТАЦИЯ', 'АКЦИИ', 'ВОЗРАЖЕНИЯ',
    'СЛЕДУЮЩИЙ_ШАГ', 'ТОН', 'ЭНЕРГИЧНОСТЬ', 'ИСПОЛЬЗОВАНИЕ_СКРИПТА',
    'ЦЕННОСТЬ_ПРОДЛЕНИЯ', 'РЕШЕНИЕ_ВОПРОСА', 'ИНИЦИАТИВА'
]

def fetch_sheet_csv(kind: str = "main", cfg: dict[str, object] | None = None):
    return _http_get_text(get_sheet_csv_url(kind, cfg))


TYPE_LABELS = {
    'новый_клиент':         'Новые клиенты',
    'продление':            'Продления',
    'входящий_вопрос':      'Входящие вопросы (сервис)',
    'ничего_не_произошло':  'Ничего не произошло',
    'all':                  'Все звонки',
}

TRANSCRIPT_COL_IDX = 21  # колонка V (0-indexed) — полный транскрипт разговора
MAX_TRANSCRIPT_CHARS = 600  # максимум символов на один транскрипт
MAX_TRANSCRIPTS_PER_MGR = 2  # сколько транскриптов на менеджера включаем в сводку

def build_summary(csv_text, date_from=None, date_to=None, call_type=None):
    """Строим компактную сводку для LLM с учётом типа звонков и транскриптов."""
    reader = csv.DictReader(io.StringIO(csv_text))
    rows = list(reader)
    headers = reader.fieldnames or []

    # Нормализуем имена колонок
    norm = {h.strip().upper(): h for h in headers}

    def g(row, col):
        return row.get(norm.get(col, col), '').strip()

    def gf(row, col):
        v = g(row, col)
        try: return float(v)
        except: return None

    # Колонка транскриптов по индексу (V = 21)
    transcript_col_name = headers[TRANSCRIPT_COL_IDX] if len(headers) > TRANSCRIPT_COL_IDX else None
    print(f'  📝 Колонка транскриптов: [{TRANSCRIPT_COL_IDX}] = "{transcript_col_name}"')

    def get_transcript(row):
        if not transcript_col_name:
            return ''
        return row.get(transcript_col_name, '').strip()

    def row_avg_score(row, score_cols):
        vals = [gf(row, c) for c in score_cols]
        vals = [v for v in vals if v is not None and 1 <= v <= 10]
        return sum(vals) / len(vals) if vals else None

    # Фильтр по дате и типу
    filtered = []
    for row in rows:
        date_str = g(row, 'ДАТА')
        if date_from and date_str and date_str[:10] < date_from:
            continue
        if date_to and date_str and date_str[:10] > date_to:
            continue
        if call_type and call_type != 'all':
            if g(row, 'ТИП_ЗВОНКА') != call_type:
                continue
        filtered.append(row)

    if not filtered:
        return None, "Нет данных за выбранный период"

    # Определяем АКТИВНЫЕ критерии для данного типа звонков
    all_score_cols_in_headers = [c for c in SCORE_COLS if norm.get(c)]
    active_score_cols = [
        c for c in all_score_cols_in_headers
        if any(gf(r, c) is not None and 1 <= gf(r, c) <= 10 for r in filtered)
    ]
    print(f'  📊 Тип: {call_type}, активные критерии: {active_score_cols}')

    def avg(lst): return round(sum(lst)/len(lst), 1) if lst else None

    # Статистика по менеджерам + сбор транскриптов
    mgr_stats = {}
    mgr_calls_data = {}  # {mgr: [(avg_score, date, transcript), ...]}

    for row in filtered:
        mgr = g(row, 'МЕНЕДЖЕР') or '—'
        if mgr not in mgr_stats:
            mgr_stats[mgr] = {'calls': 0, 'scores': [], 'crits': {}}
            mgr_calls_data[mgr] = []
        mgr_stats[mgr]['calls'] += 1
        for c in active_score_cols:
            v = gf(row, c)
            if v is not None and 1 <= v <= 10:
                mgr_stats[mgr]['crits'].setdefault(c, []).append(v)
                mgr_stats[mgr]['scores'].append(v)

        # Собираем данные для транскриптов
        call_score = row_avg_score(row, active_score_cols)
        transcript = get_transcript(row)
        if transcript and len(transcript) > 50:
            mgr_calls_data[mgr].append({
                'score': call_score or 10,
                'date': g(row, 'ДАТА')[:10],
                'transcript': transcript,
            })

    # Формируем строки по менеджерам
    mgr_lines = []
    for mgr, s in sorted(mgr_stats.items(), key=lambda x: -(avg(x[1]['scores']) or 0)):
        score = avg(s['scores'])
        crit_avgs = {c: avg(v) for c, v in s['crits'].items() if v}
        weak   = sorted(crit_avgs.items(), key=lambda x: x[1])[:3]
        strong = sorted(crit_avgs.items(), key=lambda x: -x[1])[:1]
        line = f"  • {mgr}: {s['calls']} звонков, средний балл {score or '—'}/10"
        if weak:   line += f"\n    Слабые критерии: {', '.join(f'{c}={v}' for c,v in weak)}"
        if strong: line += f"\n    Лучший критерий: {strong[0][0]}={strong[0][1]}"
        mgr_lines.append(line)

    # Общие средние по критериям
    all_crits = {}
    for row in filtered:
        for c in active_score_cols:
            v = gf(row, c)
            if v is not None and 1 <= v <= 10:
                all_crits.setdefault(c, []).append(v)
    crit_summary = sorted(
        [(c, avg(v)) for c, v in all_crits.items() if v],
        key=lambda x: x[1]
    )

    types_count = {}
    for row in filtered:
        t = g(row, 'ТИП_ЗВОНКА') or '—'
        types_count[t] = types_count.get(t, 0) + 1

    all_scores = [s for st in mgr_stats.values() for s in st['scores']]
    overall_avg = avg(all_scores)
    type_label = TYPE_LABELS.get(call_type or 'all', call_type or 'все')
    crit_block = '\n'.join(f'  {c}: {v}/10' for c, v in crit_summary) or '  (нет данных)'

    # ── Блок транскриптов ────────────────────────────────────────────────────
    # Для каждого менеджера берём 2 худших звонка (по баллу) с транскриптом
    transcript_lines = []
    sorted_mgrs = sorted(mgr_stats.keys(), key=lambda m: -(avg(mgr_stats[m]['scores']) or 0))

    for mgr in sorted_mgrs[:6]:  # не больше 6 менеджеров
        calls = sorted(mgr_calls_data.get(mgr, []), key=lambda x: x['score'])
        selected = calls[:MAX_TRANSCRIPTS_PER_MGR]
        if not selected:
            continue
        for c in selected:
            excerpt = c['transcript'][:MAX_TRANSCRIPT_CHARS]
            if len(c['transcript']) > MAX_TRANSCRIPT_CHARS:
                excerpt += '…'
            transcript_lines.append(
                f"\n[{mgr} | {c['date']} | балл {c['score']:.1f}]:\n{excerpt}"
            )

    transcript_block = ''
    if transcript_lines:
        transcript_block = (
            '\nФРАГМЕНТЫ ТРАНСКРИПТОВ (худшие звонки по баллу, для анализа стиля речи):\n'
            + '\n'.join(transcript_lines)
        )
    else:
        transcript_block = '\nТРАНСКРИПТЫ: не найдены в колонке V или слишком короткие.'

    summary_text = f"""АНАЛИТИКА ЗВОНКОВ — Client Fitness
Период: {date_from or 'начало'} — {date_to or 'конец'}
Анализируемый сегмент: {type_label}
Всего звонков: {len(filtered)}
Общий средний балл: {overall_avg}/10 (цель: 7.0)
Активные критерии ({len(active_score_cols)}): {', '.join(active_score_cols) or 'не определены'}

МЕНЕДЖЕРЫ (по убыванию среднего балла):
{chr(10).join(mgr_lines) or '  (нет данных)'}

КРИТЕРИИ ОТ ХУДШЕГО К ЛУЧШЕМУ:
{crit_block}
{transcript_block}
"""
    return summary_text, None


AI_PROMPT_CALL = """Ты эксперт по оценке качества работы менеджеров фитнес-клуба. Тебе передаётся транскрипция телефонного звонка.
ШАГ 1 — ОПРЕДЕЛИ ТИП ЗВОНКА.
Внимательно прочитай разговор и выбери ОДИН тип:
• "новый_клиент" — клиент звонит впервые или оставил заявку, интересуется абонементом, услугами, ценами, записью. Нет признаков что он уже занимается в клубе.
• "продление" — у клиента заканчивается или уже закончился абонемент / карта / услуга. Он звонит по вопросу продления, или менеджер сам звонит с предложением продлить.
• "входящий_вопрос" — клиент звонит по любому другому вопросу: расписание, тренеры, потеря карты, жалоба, предложение, технический вопрос, общая информация.
Признаки типа определяй по содержанию и смыслу разговора, не только по первым словам.
ВАЖНО: тип определяется по ТЕМЕ разговора, не по тому кто позвонил первым.
---
ШАГ 2 — ОЦЕНИ ЗВОНОК по критериям своего типа. Шкала 1–10.
Если тип = "новый_клиент", оцени:
- приветствие: представился ли менеджер, назвал ли клуб, был ли дружелюбный тон с первых секунд
- потребность: задавал ли вопросы о целях клиента, его опыте, пожеланиях — ДО презентации
- презентация: рассказал ли о подходящих абонементах/услугах, аргументировал ли ценность
- акции: упомянул ли текущие акции, спецпредложения, бонусы для нового клиента
- возражения: отработал ли сомнения клиента (дорого, подумаю, не уверен)
- следующий_шаг: договорился ли о конкретном следующем действии (визит, запись, перезвонить когда)
- тон: вежливость, грамотность речи, уважение к клиенту на протяжении всего звонка
- энергичность: был ли менеджер живым, заинтересованным, заряжал ли энергией
Остальные поля оценок (ценность_продления, решение_вопроса, инициатива) = null.
Если тип = "продление", оцени:
- приветствие: представился, назвал клуб, узнал клиента по имени
- акции: рассказал ли об акциях и спецусловиях на продление
- ценность_продления: напомнил ли клиенту о его прогрессе, результатах, важности не прерываться
- возражения: отработал ли причины почему клиент не продлевает прямо сейчас
- следующий_шаг: либо оформил продление в этом звонке, либо чётко договорился о дате и времени
- тон: вежливость и уважение на протяжении всего разговора
- энергичность: позитивный настрой, живой голос, не монотонно
Остальные поля оценок (потребность, презентация, решение_вопроса, инициатива) = null.
Если тип = "входящий_вопрос", оцени:
- приветствие: представился, назвал клуб, доброжелательный тон
- решение_вопроса: был ли вопрос клиента решён полностью — 10 значит решён, 1 значит нет
- тон: вежливость, терпение, уважение к клиенту
- инициатива: предложил ли что-то дополнительно (помочь ещё с чем-то, пригласить на занятие и т.д.)
Остальные поля оценок (потребность, презентация, акции, возражения, следующий_шаг, ценность_продления, энергичность) = null.
---
ШАГ 3 — ИТОГОВЫЙ БАЛЛ.
Посчитай среднее арифметическое ТОЛЬКО ненулевых оценок своего типа. Округли до одного знака после запятой.
---
ШАГ 4 — ТЕКСТОВЫЙ АНАЛИЗ.
резюме: 2–3 предложения о том что произошло в звонке. Факты без оценок.
главная_ошибка: самое важное что менеджер сделал неправильно или упустил. Одно конкретное действие, не абстрактно. Если ошибок не было — напиши "нет существенных ошибок".
совет: конкретное действие которое менеджер должен сделать в следующем звонке такого же типа. Одно предложение, максимально практично.
---
ШАГ 5 — ДОПОЛНИТЕЛЬНЫЕ ПОЛЯ (для всех типов звонков).
тема_обращения:
- Если тип = "новый_клиент" → напиши null
- Если тип = "продление" → напиши null
- Если тип = "входящий_вопрос" → напиши одну короткую фразу о чём был звонок (например: "расписание групп", "потеря карты", "жалоба на тренера")
НЕЛЬЗЯ писать: "входящий", "исходящий", "входящий звонок", "исходящий звонок" — это не тема обращения.
тональность_клиента: "позитивная" / "нейтральная" / "негативная" — определяй для ВСЕХ типов звонков.
отзыв_клиента: если клиент высказал жалобу, похвалу или предложение — процитируй дословно. Для ВСЕХ типов. Если ничего такого не было — напиши null.
---
ВЕРНИ РЕЗУЛЬТАТ СТРОГО В ФОРМАТЕ JSON. Никакого текста до или после JSON. Никаких пояснений. Только JSON.
{
  "тип": "новый_клиент|продление|входящий_вопрос",
  "приветствие": 0,
  "потребность": 0,
  "презентация": 0,
  "акции": 0,
  "возражения": 0,
  "ценность_продления": 0,
  "следующий_шаг": 0,
  "тон": 0,
  "энергичность": 0,
  "решение_вопроса": 0,
  "инициатива": 0,
  "итог": 0.0,
  "резюме": "...",
  "главная_ошибка": "...",
  "совет": "...",
  "тема_обращения": "...",
  "тональность_клиента": "...",
  "отзыв_клиента": "..."
}
ТРАНСКРИПЦИЯ:
"""

AI_PROMPT_SYSTEM = """Ты эксперт по управлению отделом продаж фитнес-клуба Client Fitness.
Тебе передаётся сводная аналитика по звонкам менеджеров за период: баллы по критериям и ФРАГМЕНТЫ ТРАНСКРИПТОВ худших звонков каждого менеджера.
В данных указан СЕГМЕНТ (тип звонков) — анализируй ТОЛЬКО критерии, которые присутствуют в данных для этого сегмента.
Не придумывай критерии которых нет в данных. Опирайся на числа из сводки И на содержание транскриптов.

Анализируя транскрипты обращай внимание на:
- конкретные речевые ошибки (не назвал имя, не задал вопрос о цели и т.д.)
- качество работы с возражениями (что именно говорит менеджер когда клиент сомневается)
- тон и энергетику (живой/скучный голос, паузы, слова-паразиты)
- конкретные упущенные возможности (не предложил акцию, не закрыл на визит и т.д.)

Твоя задача — дать РОПу конкретные, практичные рекомендации именно по этому сегменту.

Верни ответ строго в формате JSON (без markdown, без ```json, только сам JSON):
{
  "critical": {"title": "...", "text": "..."},
  "warning":  {"title": "...", "text": "..."},
  "positive": {"title": "...", "text": "..."},
  "summary": "Общий вывод и главная рекомендация РОПу (2-3 предложения)"
}

Требования:
- Конкретные имена менеджеров, цифры и цитаты из транскриптов
- Практичные рекомендации (что именно сделать, какую фразу использовать)
- Не более 100 слов на каждый блок
- Учитывай специфику сегмента: новый клиент = конверсия, продление = удержание, сервис = качество обработки
- Только JSON, без лишнего текста"""


# ── HTTP HANDLER ──────────────────────────────────────────────────────────────
class DashboardHandler(http.server.SimpleHTTPRequestHandler):

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/api/data':
            self.serve_sheets_data()
        elif path == '/api/meta':
            self.serve_meta()
        elif path == '/api/admin':
            self.serve_admin()
        elif path == '/api/analyze':
            self.serve_analysis()
        elif path == '/api/analyze-call':
            self.serve_call_analysis()
        elif path in ('/', '/index.html'):
            self.serve_file(str(STATIC_DIR / 'index.html'), 'text/html; charset=utf-8')
        else:
            super().do_GET()

    def query_params(self):
        if '?' not in self.path:
            return {}
        qs = self.path.split('?', 1)[1]
        params = {}
        for part in qs.split('&'):
            if '=' in part:
                k, v = part.split('=', 1)
                params[k] = urllib.parse.unquote_plus(v) if 'urllib' in dir() else v
        return params

    def serve_sheets_data(self):
        try:
            data = fetch_sheet_csv("main")
            self.send_response(200)
            self.send_header('Content-Type', 'text/csv; charset=utf-8')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            self.wfile.write(data.encode('utf-8'))
        except urllib.error.HTTPError as e:
            self.json_error(e.code, f'Google ответил {e.code}: {e.reason}')
        except Exception as e:
            self.json_error(500, str(e))

    def serve_meta(self):
        try:
            self.json_response(build_meta_payload())
        except Exception as e:
            self.json_error(500, str(e))

    def serve_admin(self):
        try:
            self.json_response(load_admin_payload())
        except urllib.error.HTTPError as e:
            self.json_error(e.code, f'Google ответил {e.code}: {e.reason}')
        except Exception as e:
            self.json_error(500, str(e))

    def serve_analysis(self):
        cfg = load_config()
        key   = cfg.get('gigachat_key', '')
        scope = cfg.get('gigachat_scope', DEFAULT_CONFIG['gigachat_scope'])
        model = cfg.get('gigachat_model', DEFAULT_CONFIG['gigachat_model'])

        if not key or key.startswith('ВСТАВЬ'):
            self.json_error(400, 'GigaChat ключ не настроен. Открой config.json и вставь ключ.')
            return

        # Параметры из query string
        qs = {}
        if '?' in self.path:
            for part in self.path.split('?',1)[1].split('&'):
                if '=' in part:
                    k,v = part.split('=',1)
                    qs[k] = urllib.parse.unquote_plus(v)

        date_from = qs.get('from', '')
        date_to   = qs.get('to', '')
        call_type = qs.get('type', 'all')

        try:
            csv_text = fetch_sheet_csv("main")
            summary, err = build_summary(csv_text, date_from or None, date_to or None, call_type)
            if err:
                self.json_error(400, err)
                return

            messages = [
                {'role': 'system', 'content': AI_PROMPT_SYSTEM},
                {'role': 'user',   'content': summary}
            ]

            raw = gigachat_chat(key, scope, model, messages)

            # Парсим JSON из ответа
            start = raw.find('{')
            end   = raw.rfind('}') + 1
            if start >= 0 and end > start:
                result = json.loads(raw[start:end])
            else:
                result = {'summary': raw, 'critical': None, 'warning': None, 'positive': None}

            self.json_response(result)

        except json.JSONDecodeError as e:
            self.json_error(500, f'GigaChat вернул не-JSON: {str(e)[:200]}')
        except Exception as e:
            print(f'  ❌ ОШИБКА в serve_analysis:')
            traceback.print_exc()
            self.json_error(500, str(e))

    def do_POST(self):
        path = self.path.split('?')[0]
        if path == '/api/analyze-call':
            self.serve_call_analysis()
        else:
            self.send_error(404)

    def serve_call_analysis(self):
        """Анализ одного звонка по транскрипту через GigaChat."""
        cfg = load_config()
        key   = cfg.get('gigachat_key', '')
        scope = cfg.get('gigachat_scope', DEFAULT_CONFIG['gigachat_scope'])
        model = cfg.get('gigachat_model', DEFAULT_CONFIG['gigachat_model'])

        if not key or key.startswith('ВСТАВЬ'):
            self.json_error(400, 'GigaChat ключ не настроен.')
            return

        # Читаем тело запроса (POST с JSON)
        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length).decode('utf-8') if content_length else '{}'
        try:
            data = json.loads(body)
            transcript = data.get('transcript', '').strip()
        except Exception:
            transcript = ''

        if not transcript or len(transcript) < 30:
            self.json_error(400, 'Транскрипт не передан или слишком короткий.')
            return

        # Обрезаем до 8000 символов чтобы не превысить лимит токенов
        if len(transcript) > 8000:
            transcript = transcript[:8000] + '…'

        print(f'  🎙️ Анализ звонка, транскрипт {len(transcript)} символов')

        try:
            messages = [
                {'role': 'user', 'content': AI_PROMPT_CALL + transcript}
            ]
            raw = gigachat_chat(key, scope, model, messages)

            start = raw.find('{')
            end   = raw.rfind('}') + 1
            if start >= 0 and end > start:
                result = json.loads(raw[start:end])
            else:
                result = {'error': 'GigaChat вернул не-JSON', 'raw': raw[:500]}

            self.json_response(result)

        except json.JSONDecodeError as e:
            self.json_error(500, f'GigaChat вернул не-JSON: {str(e)[:200]}')
        except Exception as e:
            print(f'  ❌ ОШИБКА в serve_call_analysis:')
            traceback.print_exc()
            self.json_error(500, str(e))

    def serve_file(self, filename, content_type):
        path = Path(filename)
        try:
            with path.open('rb') as f:
                data = f.read()
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.end_headers()
            self.wfile.write(data)
        except FileNotFoundError:
            self.send_error(404, f'Файл не найден: {path.name}')

    def json_response(self, payload: dict[str, object]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def json_error(self, code, msg):
        body = json.dumps({'error': msg}, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # Показываем только analyze запросы
        if 'analyze' in (args[0] if args else ''):
            print(f'  GigaChat request: {args}')


if __name__ == '__main__':
    os.chdir(DIR)
    config = load_config()
    port = int(config.get("port") or DEFAULT_CONFIG["port"])
    try:
        server = http.server.HTTPServer(('0.0.0.0', port), DashboardHandler)
    except OSError:
        print(f'Port {port} is busy. Stop the previous server first.')
        sys.exit(1)

    print('V4 dashboard started')
    print(f'URL: http://localhost:{port}')
    print(
        'Spreadsheet: '
        + (str(config.get('spreadsheet_id')) if config.get('spreadsheet_id') else 'not configured')
    )
    print(
        'GigaChat: '
        + (
            'key configured'
            if len(str(config.get('gigachat_key') or '')) > 20
            else 'set the key in config.json'
        )
    )
    print('Press Ctrl+C to stop\n')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nServer stopped.')
        server.shutdown()
