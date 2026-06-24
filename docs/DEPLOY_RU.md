# Деплой на Ubuntu 24.04

Ниже инструкция для чистого VPS. Все секреты вводятся только в `.env`, не в код.

## Вариант A. Docker Compose

1. Установить Docker:

```bash
apt update
apt install -y ca-certificates curl git
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
apt update
apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

2. Загрузить проект на сервер в `/opt/call-analyzer`.

3. Создать `.env`:

```bash
cd /opt/call-analyzer
cp .env.example .env
nano .env
```

4. Заполнить `config/managers.json` и `prompt.txt`.

5. Запустить:

```bash
docker compose up -d --build
docker compose logs -f call-analyzer
```

6. Проверить:

```bash
curl http://127.0.0.1:8000/health
```

Ожидаемый ответ:

```json
{"status":"ok"}
```

7. В OnlinePBX указать webhook URL. Ссылку не нужно брать из Albato: теперь webhook принимает этот Python-сервис.

```text
http://SERVER_IP:8000/webhooks/onlinepbx
```

## Вариант B. systemd без Docker

1. Установить Python и git:

```bash
apt update
apt install -y python3.12 python3.12-venv git
```

2. Создать пользователя и каталог:

```bash
useradd --system --create-home --shell /usr/sbin/nologin call-analyzer
mkdir -p /opt/call-analyzer
chown -R call-analyzer:call-analyzer /opt/call-analyzer
```

3. Загрузить проект в `/opt/call-analyzer`.

4. Установить зависимости:

```bash
cd /opt/call-analyzer
python3.12 -m venv .venv
.venv/bin/pip install -e ".[sheets]"
cp .env.example .env
nano .env
```

5. Заполнить `config/managers.json` и `prompt.txt`.

6. Установить сервис:

```bash
cp deploy/systemd/call-analyzer.service /etc/systemd/system/call-analyzer.service
systemctl daemon-reload
systemctl enable --now call-analyzer
systemctl status call-analyzer
```

7. Смотреть логи:

```bash
journalctl -u call-analyzer -f
tail -f /opt/call-analyzer/logs/errors.log
```

## Пакетная обработка

Для обработки прошлого периода:

```bash
cd /opt/call-analyzer
.venv/bin/python analyzer.py --from 2026-03-01 --to 2026-03-31
```

Для Docker:

```bash
docker compose exec call-analyzer python analyzer.py --from 2026-03-01 --to 2026-03-31
```

## Проверка локальных MP3 перед сдачей

Если заказчик прислал записи файлами, их можно прогнать без webhook:

```bash
docker compose exec call-analyzer python analyzer.py --recordings /app/recordings
```

Файл должен называться в формате:

```text
2026-04-21_[19_02_19]_79852768580_106.mp3
```

Из имени берутся дата, время, номер клиента и добавочный менеджера.

## Что проверить перед сдачей

- `curl /health` возвращает `{"status":"ok"}`.
- Звонок короче 30 секунд не попадает в транскрибацию.
- Повторный webhook с тем же `uuid` не создает дубль.
- `prompt.txt` меняется без перезапуска.
- `config/managers.json` меняется без перезапуска.
- В таблице появляются строки в структуре Google Sheets заказчика.
- На 5 реальных звонках есть корректные транскрипты, JSON-анализ и строки в таблице.
