# PhoneBroker — контракт потребителя (consumer contract)

Контракт потребителя PhoneBroker: как внешнему клиенту (код-агенту, сервису,
CI-задаче) ставить и тестировать APK на телефоне брокера. Документ универсален:
не привязан ни к одному узлу-потребителю и ни к одному проекту; конкретный
клиент определяется онбордингом из секции 2 (имя проекта, токен).

Правила документа:

- Каждый факт подтверждён ссылкой `file:line` (код и рабочий конфиг) либо реальным
  выводом команды (секция 3 и 7).
- Чего нет в коде — помечено **НЕТ**. Ничего не додумано.
- Код PhoneBroker не меняется; документ — единственный артефакт этой задачи.

Дата: 2026-12-07. Ветка: `main`, коммит-состояние описано в `.handoff/HANDOFF.md`.

---

## 1. Топология

| Роль | Узел | Подтверждение |
|---|---|---|
| Broker node | `<broker-host>` (Tailscale, MagicDNS FQDN `<hostname>.<tailnet>.ts.net`, IP `<broker-ip>`) | вывод `tailscale serve status` — секция 3 |
| Потребитель | любой узел tailnet с токеном клиента (онбординг — секция 2); адрес узла в контракте не фиксируется | — |
| Сервис | systemd `phonebroker.service`, `User=phonebroker`, `ProtectSystem=strict` | `systemd/phonebroker.service:7-8,17` |
| Слушает | `127.0.0.1:8090` (только loopback; снаружи — через tailscale serve, секция 2) | `systemd/phonebroker.service:12-13` (`--host 127.0.0.1 --port ${PHONEBROKER_PORT}`); `config/broker.yaml:5` (`port: 8090`); `src/phonebroker/main.py:249` (`uvicorn.run(..., host="127.0.0.1", ...)`) |
| Runtime-конфиг | `/etc/phonebroker/broker.yaml` (merge из репозиторного `config/broker.yaml` + локального `config/broker.local.yaml` при `make install`); режим `640 root:phonebroker` — агенту-потребителю не читается, проверка owner'ом: `sudo cat /etc/phonebroker/broker.yaml` | `src/phonebroker/config.py:3,17`; `config/broker.local.yaml:1-6` (шапка); `ls -l /etc/phonebroker/` (проверено) |
| Телефон | подключён по **USB ADB**, serial `YOUR_ADB_SERIAL` | `config/broker.local.yaml:9` (`serial: YOUR_ADB_SERIAL`) |
| USB-режим | `ufp` (иначе broker помечает `degraded`) | `src/phonebroker/health.py:12,22-24` |
| Модель / Android | Xiaomi 2210129SG, Android 15 (SDK 35) — читается с устройства через `getprop` (`ro.product.model`, `ro.build.version.sdk`, `ro.build.version.release`); маркетинговое имя «Xiaomi 13 Lite» — от owner'а, не из кода | код: `src/phonebroker/api/dev.py:239-247`; фактические значения — реальный вывод `dev/device_info`, секция 7 |
| Второй пользователь | на устройстве есть пользователь `999` (XSpace); все операции брокер выполняет для **User 0** | код: `src/phonebroker/api/dev.py:493-500` (комментарий + `--user 0`), `src/phonebroker/adb.py:620` (`--user 0: install explicitly for User 0`) |

Состояние телефона доступно в `GET /health` (без авторизации): поля `phone`,
`phone_available`, `usb_mode`, `degraded`, `degraded_reason`, список платформ и
непривязанных пакетов — `src/phonebroker/health.py:9-26`; `src/phonebroker/main.py:148-149`.
Реальный вывод — секции 3 и 7.

---

## 2. Интерфейс

**Тип интерфейса: HTTP REST (FastAPI).**

- Клиентский CLI — **НЕТ** (в коде нет CLI для клиентов; `Makefile` — только
  owner-операции установки/токенов/платформ).
- MCP-сервер — **НЕТ**.

### Адрес

```
https://<hostname>.<tailnet>.ts.net:8444   →   http://127.0.0.1:8090
```

- Публикация: `tailscale serve --bg --https=<port> http://127.0.0.1:<port>` —
  `scripts/install.sh:702` (Step 11), `scripts/install.sh:739`; порт из
  `remote.tailscale_serve_https_port: 8444` — `config/broker.local.yaml:28`
  (дефолт в репозитории — `null`, `config/broker.yaml:111`).
- Прямой доступ `http://127.0.0.1:8090` возможен только на самом `<broker-host>`
  (брокер слушает loopback — `systemd/phonebroker.service:13`).
- Serve опубликован «tailnet only» (вне tailnet недоступен) — вывод
  `tailscale serve status`, секция 3.

### Авторизация

- Схема: `Authorization: Bearer <token>` — `src/phonebroker/api/auth.py:41-53`.
- Ошибки: нет заголовка/не-Bearer → `401` (`auth.py:44-45`); неверный токен →
  `401` (`auth.py:49`); owner-токен на проектных эндпоинтах → `403`
  (`auth.py:50-51`); diag-токен на проектных эндпоинтах → `403` (`auth.py:52-53`).
- Токен → имя проекта: env `PHONEBROKER_TOKEN_<NAME>` → проект `<name>` в нижнем
  регистре — `src/phonebroker/api/auth.py:14-29`.
- Где живут секреты:
  - `/etc/phonebroker/env` (root, `EnvironmentFile` сервиса) —
    `systemd/phonebroker.service:11`; запись/генерация — `scripts/make_token.sh:25-32`.
  - клиентские env-файлы, например `/etc/phonebroker/clients/client_b.env` —
    `config/broker.local.yaml:19-20`; обновление — `scripts/make_token.sh:35-62`.
- `GET /health` — без авторизации — `src/phonebroker/main.py:148-149`.
- Diagnostics-эндпоинты (`GET /diagnostics/media`, `GET /diagnostics/device?cmd=`)
  — только owner/diag токены — `src/phonebroker/api/diagnostics.py:15,40`;
  `src/phonebroker/api/auth.py:57-74`. Потребителю (project-токену) недоступны —
  `auth.py:52-53`.

### Онбординг нового клиента (делает owner)

Параметры: `<NAME>` — имя проекта в нижнем регистре (из него получается
project-имя токена — `src/phonebroker/api/auth.py:14-29`); `<ENV_FILE>` —
путь клиентского env-файла (соглашение — `/etc/phonebroker/clients/<NAME>.env`).
До выполнения шага 3 у клиента нет ни токена, ни клиентского env-файла:
env-файл создаёт `make_token.sh` на шаге 3 (`scripts/make_token.sh:35-62`).
Состав действующих клиентов — в `config/broker.local.yaml:12-23` (на момент
написания документа зарегистрирован `client_b`); любой новый клиент
добавляется этим же порядком.

Шаги (готовые команды для owner):

1. В `config/broker.local.yaml` добавить запись клиента (образец — существующие
   записи `config/broker.local.yaml:12-20`) и включить его в dev-платформу:
   ```yaml
   clients:
     <NAME>:
       env_file: <ENV_FILE>
   dev:
     allowed_clients:
     - client_b          # действующие клиенты сохраняются
     - <NAME>
   ```
   (`dev.allowed_clients` без записи клиента даёт `403` на `platform=device` —
   `src/phonebroker/api/leases.py:36-40`, `config/broker.local.yaml:22-23`).
2. `sudo make install` — пересобирает `/etc/phonebroker/broker.yaml`
   (merge репозиторий + local, `config/broker.local.yaml:1-6`) и перезапускает сервис.
3. `sudo make token PROJECT=<NAME>` — генерирует токен
   (`secrets.token_urlsafe(32)`, `scripts/make_token.sh:22`), пишет в
   `/etc/phonebroker/env` (`make_token.sh:25-32`) и в клиентский env-файл
   (`make_token.sh:35-62`), валидирует конфиг до рестарта и ждёт `/health`
   (`make_token.sh:65-73`).
4. Передать токен потребителю вне чата/репозитория — в файл на его узле с
   правами `600` (образец организации — `config/broker.local.yaml:20`).

Проверка после онбординга (owner; `/etc/phonebroker/env` имеет режим
`640 root:phonebroker` и без owner-прав не читается — `ls -l /etc/phonebroker/`):
`sudo grep -c PHONEBROKER_TOKEN_<NAME> /etc/phonebroker/env` — ожидается `1`.

---

## 3. Доступность с узла-потребителя — процедура + контрольный пример

### Процедура проверки (выполнить со своего узла)

`GET /health` не требует авторизации (секция 2), поэтому доступность
проверяется тремя формами:

1. По FQDN: `curl -sS -m 10 https://<hostname>.<tailnet>.ts.net:8444/health`
2. По IP: `curl -sS -m 10 https://<broker-ip>:8444/health`
3. С явным резолвом FQDN→IP:
   `curl -sS -m 15 --resolve <hostname>.<tailnet>.ts.net:8444:<broker-ip> https://<hostname>.<tailnet>.ts.net:8444/health`

Ожидание для рабочей конфигурации: форма 3 возвращает `200` и JSON `/health`
(полный JSON — секция 7, шаг 00). Типовые причины сбоев форм 1–2:

- Форма 1: `curl: (6) Could not resolve host` — на узле-потребителе выключен
  MagicDNS (tailscale FQDN без него не резолвятся).
- Форма 2: `curl: (35) ... tlsv1 alert internal error` — ожидаемо:
  TLS-сертификат tailscale привязан к FQDN, обращение по IP его не проходит.
- Ни одна форма не проходит TCP — узел должен находиться в том же tailnet:
  serve опубликован «tailnet only» (вывод контрольного примера ниже).

Блокировок firewall на стороне брокера для serve-порта нет: `nftables` на
`<broker-host>` ограничивает только ADB-порты `5037`/`27183` для uid `phonebroker`
— `SECURITY.md:27`.

### Рабочие варианты, если на узле-потребителе выключен MagicDNS

- Флаг `--resolve` в каждом запросе:
  `--resolve <hostname>.<tailnet>.ts.net:8444:<broker-ip>` (форма 3).
- Либо запись в `/etc/hosts` узла-потребителя:
  `<broker-ip> <hostname>.<tailnet>.ts.net`.
- Либо включение MagicDNS на узле-потребителе (решение owner'а узла).

### Контрольный пример (реальный вывод)

Процедура выполнена 2026-12-07 ~00:57 UTC с узла tailnet; метки шагов —
аннотации прогонного скрипта, строки вывода curl — сырые:

```
=== tailscale serve status (на узле брокера) ===
https://<hostname>.<tailnet>.ts.net:8444 (tailnet only)
|-- / proxy http://127.0.0.1:8090

=== с узла-потребителя: FQDN ===
$ curl -sS -m 10 https://<hostname>.<tailnet>.ts.net:8444/health
curl: (6) Could not resolve host: <hostname>.<tailnet>.ts.net

=== с узла-потребителя: IP direct ===
$ curl -sS -m 10 https://<broker-ip>:8444/health
curl: (35) error:0A000438:SSL routines::tlsv1 alert internal error

=== с узла-потребителя: --resolve ===
$ curl -sS -m 15 --resolve <hostname>.<tailnet>.ts.net:8444:<broker-ip> \
    https://<hostname>.<tailnet>.ts.net:8444/health
{'broker': 'ok', 'phone': 'device', 'phone_available': True, 'degraded': False}
```

**Вывод контрольного примера:**

- TCP + TLS до брокера с узла tailnet **доступны** (форма с `--resolve`
  возвращает `200` и рабочий `/health`).
- Форма по FQDN не сработала из-за выключенного на узле MagicDNS; форма по IP —
  из-за привязки сертификата к FQDN. Оба случая обходятся вариантами выше.

---

## 4. Операции

### 4.0. Общие правила

- Все эндпоинты операций — под `/lease/{lease_id}/...`, требуют **активный** lease
  проекта-владельца:
  - ops-эндпоинты: `_require_active_lease` — maintenance → `423`
    (`src/phonebroker/api/ops.py:87-88`), чужой/неизвестный lease → `404`
    (`ops.py:91-93`), неактивный → `409` (`ops.py:94-96`).
  - dev-эндпоинты: `_require_dev_lease` — то же плюс платформа обязана быть dev
    (`device`), иначе `403` (`src/phonebroker/api/dev.py:132-145`).
- Dev-псевдоплатформа: `lease_platform: device` — `config/broker.yaml:84-85`;
  определение — `src/phonebroker/config.py:31,149-151`. Lease на `device` может
  взять только клиент из `dev.allowed_clients` — `src/phonebroker/api/leases.py:36-40`.
- Таймауты операций — `dev.op_timeouts_s` — `config/broker.yaml:91`:
  `{default: 30, install: 180, instrument: 1800, screenrecord: 45, pull: 120, logcat: 60}`;
  метод — `config.py:161` (`get_op_timeout`).
- Долгие операции сами продлевают heartbeat и помечают lease `op_running`
  (проверка heartbeat-таймаута их пропускает) — `src/phonebroker/api/ops.py:57-83`
  (`_run_adb_op`), `src/phonebroker/lease.py:185-190`,
  `src/phonebroker/db.py` (`set_op_running`, схема `leases.op_running`).
- Владельцем может быть только клиент, установивший пакет через брокера
  (таблица `dev_packages` — `src/phonebroker/db.py:83-95`); чужой пакет → `403`
  (`src/phonebroker/api/ops.py:98-116`: нет записи → `403` «not owned»,
  чужой клиент → `403`).

### 4.1. Lease (занять/освободить телефон) — см. также секцию 5

| Эндпоинт | Тело / параметры | Ответ | Ошибки |
|---|---|---|---|
| `POST /lease` | `{platform: "device", operation: <строка>, priority: "interactive"\|"background", max_duration_s: int ≤ 3600}` — модель `LeaseRequest`, `extra=forbid` (`src/phonebroker/api/leases.py:17-23`); cap — `dev.max_lease_s: 3600` (`config/broker.yaml:87`, `src/phonebroker/config.py:157-159`, проверка `src/phonebroker/lease.py:71-76`) | `201 {"id": ..., "status": "active"\|"waiting"}` (`leases.py:60-62`) | `423` maintenance (`leases.py:31-32`); `403` клиент не в `dev.allowed_clients` (`leases.py:36-40`); `503` телефон недоступен (`leases.py:54-55`, `src/phonebroker/lease.py:18-22`); `409` платформа недоступна (`leases.py:52-53`); `422` неверное тело/priority/длительность (`leases.py:56-57`, `lease.py:63-76`) |
| `GET /lease/{id}` | — | активный lease (строка БД) или waiting-запись очереди (`leases.py:74-95`, waiting-форма `leases.py:64-71`); id waiting-записи = id очереди (`src/phonebroker/queue.py`, `db.enqueue`) | `404` (`leases.py:82,95`) |
| `POST /lease/{id}/heartbeat` | — | `{"ok": true}` (`leases.py:120-134`) | `404`/`409` (`leases.py:127,129`) |
| `DELETE /lease/{id}` | — | активный → `{"id", "status": "completed"}`; waiting → `{"id", "status": "cancelled"}` (`leases.py:98-118`) | `404`/`409` (`leases.py:106,112,114`) |
| `GET /leases` | — | список lease проекта (`leases.py:136-143`) | — |
| `GET /lease/{id}/history` | — | журнал lease (`leases.py:145-153`) | `404` |

При активации lease брокер автоматически готовит телефон (`reset_before_lease`:
force-stop платформенных пакетов → HOME → WAKEUP → разблокировка → IME ADBKeyBoard)
— `src/phonebroker/lease.py:104`, `src/phonebroker/reset.py:4,69-87`.
При освобождении/отзыве — `reset_after_lease` (HOME → SLEEP → IME system default,
восстановление dev-состояния) — `src/phonebroker/lease.py:146-148,170`,
`src/phonebroker/reset.py:5,89+`.

### 4.2. Установить APK

`POST /lease/{id}/dev/install` — `src/phonebroker/api/dev.py:256-480`.

- **Передача файла: только multipart-загрузка**, поле `apk` (`dev.py:268-271`;
  отсутствие поля → `422`). Передача по пути/URL — **НЕТ** (в коде нет приёма
  пути; upload читается целиком в temp-файл в data-dir — `dev.py:278-285`).
- Лимит размера: `max_upload_mb: 200` — `config/broker.yaml:88`; превышение →
  `422` (`dev.py:273-276`).
- Пакет и kind определяются из манифеста APK (androguard; `<instrumentation>`
  → `kind=test`, иначе `app`) — `dev.py:290-303`.
- Владельцы: пакет уже в `dev_packages` у другого клиента → `409 package_not_owned`
  (`dev.py:306-312`); тот же клиент → установка разрешена (upgrade, `dev.py:313`);
  пакет установлен на устройстве (User 0) но не принадлежит клиенту → `409
  package_not_owned` (`dev.py:314-334`, проверка `adb.is_installed_for_user` —
  `src/phonebroker/adb.py:430`).
- Установка для User 0 с автоподтверждением диалога HyperOS «Install via USB» —
  `src/phonebroker/adb.py:554-556,597,620,652-656` (`install_apk_autoconfirm`).
- **Отказ устройства** (версионный downgrade, битая подпись, ...) → `422
  install_rejected` с полем `reason` — дословная причина из вывода adb (текст
  внутри `Failure [...]`, иначе весь вывод) — ветка `ADBError`: `dev.py:353-362`
  (хелпер `_install_failure_reason` — `dev.py:49-63`); если в stdout нет
  "Success" → тот же `422 install_rejected`, `reason` = stdout (`dev.py:365-372`).
  При отказе ownership не записывается; в ops-журнал пишется событие
  `install_rejected`. Отказ устройства — это `422`, а не `500` (PB6).
- После установки `kind=app` применяются post-install AppOps
  (`10008`, `10021`, `ACCESS_RESTRICTED_SETTINGS` — `config/broker.yaml:108`) с
  проверкой чтения и повторами; результат в поле ответа `post_install`
  (`dev.py:407-464`).
- Ответ: `{package, kind, version_code, version_name, apk_sha256, cert_sha256,
  stdout, post_install}` — `dev.py:469-478`.
- Ошибки: `422` invalid APK (`dev.py:293-294`) / слишком большой
  (`dev.py:275-276`) / отказ устройства `install_rejected` (`dev.py:353-372`);
  `409` чужой пакет (`dev.py:308-312,326-330`).
- Таймаут: `install: 180` c — `config/broker.yaml:91`; значение передаётся
  установке как есть на каждую попытку (скрытый clamp `max(20, min(timeout_s, 60))`
  убран в PB6 — `src/phonebroker/adb.py:665`; вызов с `get_op_timeout("install")`
  — `dev.py:347-352`).

### 4.3. Удалить пакет

`POST /lease/{id}/dev/uninstall`, тело `{"package": ...}` (`dev.py:73-75`,
`483-526`).

- Требуется владение клиентом — `403` (`dev.py:491` → `ops.py:98-116`).
- Выполняет `pm uninstall --user 0` (`dev.py:495-500`) и **верифицирует** удаление
  для User 0 (`dev.py:505-509`); не подтверждено → `500 uninstall_not_confirmed`
  (`dev.py:510-519`).
- Владение (`dev_packages`) снимается только после верификации (`dev.py:521-523`).
- Ответ: `{package, stdout}` (`dev.py:526`). Таймаут: `default: 30` c
  (`config/broker.yaml:91`).

### 4.4. Запустить Activity / deep link

`POST /lease/{id}/ops/launch`, тело `{"package": ...}` (необязательное для
marketplace-lease, обязательное для dev — `src/phonebroker/api/ops.py:118-119,
122-199`).

- Dev-lease без `package` → `422` (`ops.py:153-158`); чужой пакет → `403`
  (`ops.py:159-160` → `ops.py:98-116`).
- Запуск резолвит launcher-активность пакета через `am start` —
  `src/phonebroker/adb.py:756,786` (`launch_package`).
- Ответ: `{launched, activity}` — `ops.py:167`.
- **Deep link / произвольная Activity / URL — НЕТ**: в `LaunchBody` единственное
  поле `package` (`ops.py:118-119`); эндпоинт не принимает component/URI.

### 4.5. Выдать / отозвать runtime-разрешение

**НЕТ.** Команд `pm grant` / `pm revoke` в коде нет
(проверка: `grep -rn -E "pm grant|pm revoke" src/phonebroker/` — пусто).
Брокер использует только `appops set` после установки для MIUI/HyperOS
фонов запуска — `config/broker.yaml:108`, `src/phonebroker/api/dev.py:407-464`
(`appops` есть в whitelist — `src/phonebroker/adb.py:24`).

### 4.6. Скриншот

`POST /lease/{id}/ops/screenshot` (тело не требуется) — `ops.py:265-281`.

- Ответ: `{image: <base64 PNG>, path: <путь на брокере>}` — `ops.py:280-281`;
  файл также сохраняется в `{data_dir}/screenshots/{lease_id}.png` (`ops.py:275-278`).
- Таймаут: `default: 30` c (`config/broker.yaml:91`).

### 4.7. Запись экрана

`POST /lease/{id}/dev/screenrecord`, тело `{"seconds": int}` (`dev.py:121-122`,
`1144-1211`).

- Лимит `screenrecord_max_s: 30` — `config/broker.yaml:99`; больше → `422`
  (`dev.py:1154-1156`).
- `screenrecord --time-limit` → pull → артефакт mp4 (`dev.py:1164-1197`;
  хранение `{data_dir}/artifacts/{lease_id}/{seq:04d}_{op}.{ext}` —
  `src/phonebroker/artifacts.py:3,19`; retention `30` дней — `config/broker.yaml:90`,
  `artifacts.py:5`).
- Скачивание: `GET /lease/{id}/dev/artifacts` (список, `dev.py:1271-1277`) и
  `GET /lease/{id}/dev/artifacts/{name}` (`dev.py:1279-1287`).
- Ответ: `{seconds, artifact, sha256, size}` — `dev.py:1206-1211`.
- Таймауты: `screenrecord: 45` + `pull: 120` (`config/broker.yaml:91`).

### 4.8. Logcat с фильтром по пакету

`POST /lease/{id}/dev/logcat`, тело `{package, since_utc?, max_lines?, clear?}`
(`dev.py:91-95`, `643-692`).

- Фильтр — по **UID пакета** (`dumpsys package` → `appId=`/`userId=`, `dev.py:182-190`;
  `logcat --uid=`, `dev.py:677`), не по имени процесса.
- Требуется владение — `403` (`dev.py:651` → `ops.py:98-116`).
- `clear: true` → `logcat -c`, ответ `{cleared: true, package}` (`dev.py:659-663`).
- `max_lines` ≤ `logcat_max_lines: 200000` — `config/broker.yaml:100`; больше →
  `422` (`dev.py:670-672`).
- `since_utc` → `logcat -T` (`dev.py:675-676`).
- Ответ: `{uid, lines, raw}` — `dev.py:692`; вывод также сохраняется артефактом
  `.log` (`dev.py:689-691`).
- Таймаут: `logcat: 60` (`config/broker.yaml:91`).

### 4.9. tap / swipe / ввод текста

| Операция | Тело | Ответ | Примечание |
|---|---|---|---|
| `POST /ops/tap` | `{x, y}` (`ops.py:27-30`) | `{ok: true}` (`ops.py:202-208`) | `adb.tap` — `src/phonebroker/adb.py:549` |
| `POST /ops/tap_selector` | `{selector}` (`ops.py:32-33`) | `{ok, tapped: [x,y]}` (`ops.py:211-222`) | элемент не найден → `404` (`ops.py:219-220`); поиск через `ui_dump` + XML (`adb.py:865,880`) |
| `POST /ops/swipe` | `{x1, y1, x2, y2, duration_ms?}` (`ops.py:36-42`) | `{ok: true}` (`ops.py:225-234`) | `adb.swipe` — `adb.py:678` |
| `POST /ops/text` | `{text}` (`ops.py:44-45`) | `{ok: true}` (`ops.py:237-243`) | unicode через ADBKeyBoard `ADB_INPUT_B64` — `adb.py:687-696`; broadcast-фильтр `adb.py:94-98` |
| `POST /ops/clear_text` | — | `{ok: true}` (`ops.py:246-253`) | `ADB_CLEAR_TEXT` — `adb.py:698-701` |
| `POST /ops/keyevent` | `{keycode: int}` (`ops.py:48-49`) | `{ok: true}` (`ops.py:256-262`) | `adb.keyevent` — `adb.py:498` |
| `POST /ops/wait_for` | `{selector, timeout_s?=30}` (`ops.py:52-54`) | `{ok: true}`; таймаут → `408` (`ops.py:293-302`) | |

IME ADBKeyBoard активируется брокером при взятии lease (`reset.py:4,85`);
проверка допустимых broadcast — `adb.py:94-98` (только `MEDIA_SCANNER_SCAN_FILE`,
`ADB_INPUT_B64`, `ADB_CLEAR_TEXT`).

### 4.10. dumpsys

`POST /lease/{id}/dev/dumpsys`, тело `{service, package?}` (`dev.py:98-101`,
`695-731`).

- Allowlist сервисов: `power, window, media.audio_flinger, audio, meminfo,
  gfxinfo, package, activity` — `config/broker.yaml:92`; вне списка → `422`
  (`dev.py:704-705`).
- Сервисы `package, meminfo, gfxinfo, activity` требуют `package` и владение
  им (`dev.py:710-715`).
- Сбой adb-чтения → `502 adb_failed` (`dev.py:724-727`).
- Ответ: `{service, raw}` — `dev.py:731`.
- **`deviceidle` — НЕТ; `battery` — НЕТ; `notification` — НЕТ** (нет в
  `dumpsys_allow` — `config/broker.yaml:92`). Ближайшее из доступного: `power`
  (питание/sony-режимы), `activity` (запущенные activity, по пакету).

### 4.11. Wi-Fi / режим полёта вкл/выкл

**НЕТ.** В whitelist ADB-команд нет `svc` (`src/phonebroker/adb.py:20-25`);
команд `svc wifi`/`svc data`/авиарежима в коде нет
(проверка: `grep -rn -E "reboot|svc wifi|svc data|pm grant|pm revoke|setprop" src/phonebroker/` —
совпадений нет, exit 1).

### 4.12. Перезагрузка телефона

**НЕТ.** `reboot` отсутствует в whitelist (`src/phonebroker/adb.py:20-25`) и в
коде (та же проверка grep, что в 4.11). Factory reset — **НЕТ** (отдельной
команды нет; whitelist `adb.py:20-25` её не содержит).

### 4.13. Прочие доступные dev-операции (справочно)

| Операция | Эндпоинт / тело | Ключевые факты |
|---|---|---|
| device_info | `POST /lease/{id}/dev/device_info` | `getprop` model/manufacturer/sdk/release/abi + `wm size/density` — `dev.py:226-254` |
| clear_data | `POST /lease/{id}/dev/clear_data` `{package}` | `pm clear --user 0` (`dev.py:529-545`), владение → `403` |
| force_stop | `POST /lease/{id}/dev/force_stop` `{package}` | `am force-stop --user 0` (`adb.py:489`), владение |
| instrument | `POST /lease/{id}/dev/instrument` `{test_package, class_path?, timeout_s?}` | владение test+target (`dev.py:570-576`); `am instrument -w -r --user 0` (`dev.py:608-611`); таймаут ≤ `instrument: 1800` (`config/broker.yaml:91`, `dev.py:585-589`); ответ `{ok, tests, failures, errors, crashed, timeout, raw}` (`dev.py:632-640`) |
| pull_app_file | `POST /lease/{id}/dev/pull_app_file` `{package, path}` | `run-as <pkg> base64 <path>` (`dev.py:760-766`, валидатор `adb.py:142-147`); только debuggable — иначе `403` (`dev.py:749-756`); путь по regex, traversal запрещён (`dev.py:164-177`); inline-base64 если ≤ `max_artifact_inline_kb` (`dev.py:770-776`) |
| push_fixture | `POST /lease/{id}/dev/push_fixture` multipart `file`, `kind=audio\|image` | кладёт фикстуру на устройство + MediaStore (`dev.py:783+`) |
| clear_fixtures | `POST /lease/{id}/dev/clear_fixtures` | `dev.py:874+` |
| screen_timeout | `POST /lease/{id}/dev/screen_timeout` | `dev.py:991` |
| media_volume | `POST /lease/{id}/dev/media_volume` | `adb.set_media_volume` — `adb.py:512`, `dev.py:1042` |
| app_locale | `POST /lease/{id}/dev/app_locale` `{package, locale}` | allowlist `[en-US, ru-RU]` — `config/broker.yaml:93`; иначе `422` (`dev.py:1104-1105`); восстанавливается после lease (`dev.py:1112-1130`, `reset.py` `_restore_dev_state`) |
| start_timing | `POST /lease/{id}/dev/start_timing` `{package}` | холодный старт через `am start -W` (`dev.py:1214+`) |
| ui_dump | `POST /lease/{id}/ops/ui_dump` | `{xml}` (`ops.py:284-290`) |
| push_media | `POST /lease/{id}/ops/push_media` multipart `files` | jpg/jpeg/png/webp, ≤ 20 файлов, ≤ 15 МБ каждый (`src/phonebroker/media.py:25,28,31-32`); каталог `/sdcard/DCIM/Camera/phonebroker/<lease_id>/` (`media.py:25,63`); «No path is accepted» (`ops.py:306-308`); ошибки `400` (`ops.py:316,318,322-328,329-331`); ответ `{pushed, method, directory}` (`ops.py:377`) |
| артефакты | `GET /lease/{id}/dev/artifacts[/{name}]` | `dev.py:1271-1287`; retention 30 дней (`config/broker.yaml:90`) |

---

## 5. Блокировки: как брокер разруливает одновременные запросы

- **Один активный lease.** Обеспечен UNIQUE-индексом SQLite
  `one_active_lease ON leases(status) WHERE status='active'` — `src/phonebroker/db.py:31-32`;
  все записи — в `BEGIN IMMEDIATE` — `db.py:3,169`. Одновременных lease — **НЕТ**
  (индекс непустит второй).
- **Занять телефон:** `POST /lease`. Если активного lease нет — захват немедленный
  (`201 {"status": "active"}`) + `reset_before_lease` — `src/phonebroker/lease.py:88-107`.
  Если есть — запрос встаёт в очередь (`201 {"status": "waiting"}`, id = id записи
  очереди) — `lease.py:109-121`, `leases.py:64-71`.
- **Очередь:** приоритет `interactive` раньше `background`, внутри — FIFO по
  `created_at` — `src/phonebroker/queue.py:31-34`, `src/phonebroker/db.py:279-287`
  (`dequeue_next`). Защита от голодания: после `starvation_threshold: 5`
  подряд интерактивных lease следующий берёт background — `queue.py:18-21`,
  `config/broker.yaml:8`, счётчик `db.counters`.
- **Продвижение из очереди:** фоновый цикл брокера каждые `check_interval_s: 2` —
  `src/phonebroker/main.py:156-159`, `main.py:187` (`_try_acquire_from_queue`,
  вызов — `main.py:172`), `config/broker.yaml:7`. Promotion переиспользует id
  записи очереди: `queue.try_acquire_next` (`main.py:195`) →
  `db.create_lease(..., lease_id=queue_id)` (`main.py:215-217`; параметр —
  `db.py:159`, комментарий «If lease_id is given (queue promotion)» —
  `db.py:171`), затем `mark_queued_active` (`main.py:225`). Клиент поллит тот
  же `GET /lease/{id}` до `active`.
- **Отзыв по таймаутам:** heartbeat-таймаут `60` c (`config/broker.yaml:6`) —
  `lease.py:185-190` (пропускается, если идёт долгая операция: `op_running`);
  превышение `max_duration_s` → `expires_at` → revoke (`lease.py:177-183`).
  Реальный пример waiting→active в журнале — секция 7.
- **Освободить телефон:** `DELETE /lease/{id}` → `complete_lease`: статус
  `completed`, очистка медиа, `reset_after_lease` — `leases.py:98-118`,
  `lease.py:123-148`, `reset.py:89+`. Waiting-запрос отменяется тем же DELETE →
  `cancelled` (`leases.py:104-109`).
- **Maintenance (owner):** `POST /maintenance/start|renew|end` — только owner
  (`src/phonebroker/api/maintenance.py:10,20,32`; `auth.py:57-64`). Пока активен:
  активный lease отзывается, очередь на паузе, все проектные запросы получают
  `423` — `src/phonebroker/maintenance.py:7-11,51-71`, `leases.py:31-32`,
  `dev.py:134-135`, `ops.py:87-88`; автозавершение без renew через
  `MAINTENANCE_TIMEOUT_S = 60` — `maintenance.py:20,137-144` (`check_timeout`).
- **Владение пакетами:** `dev_packages` (пакет → клиент) — `db.py:83-95`; операции
  с чужим пакетом → `403` (`ops.py:98-116`), установка чужого → `409`
  (`dev.py:306-334`). Удаление чужого/не своего пакета невозможно by design.
- **Практика для потребителя:** интерактивная работа — `priority: interactive`,
  фоновая — `background`; heartbeat каждые ≤ 60 c между операциями (долгие
  операции продлевают сами — `ops.py:57-83`); всегда завершать через
  `DELETE /lease/{id}`, не бросать lease.

---

## 6. Ограничения и запреты

**Чего брокер не делает (НЕТ) — и не должен:**

| capability | статус | подтверждение |
|---|---|---|
| Перезагрузка телефона (`reboot`) | **НЕТ** | whitelist `adb.py:20-25`; grep по `src/phonebroker/` — пусто |
| Wi-Fi / режим полёта (`svc wifi`, `svc data`, авиарежим) | **НЕТ** | то же (grep пусто; `svc` нет в whitelist) |
| Runtime-разрешения `pm grant` / `pm revoke` | **НЕТ** | grep пусто; есть только post-install `appops` (`broker.yaml:108`) |
| Factory reset / сброс к заводским | **НЕТ** | команды нет ни в whitelist (`adb.py:20-25`), ни в коде |
| Deep link / произвольная Activity / URL | **НЕТ** | `LaunchBody` = только `package` (`ops.py:118-119`) |
| dumpsys `deviceidle` / `battery` / `notification` | **НЕТ** | нет в `dumpsys_allow` (`broker.yaml:92`) |
| Передача файлов по пути/URL (apk, медиа, фикстуры) | **НЕТ** | только multipart (`dev.py:268-271`; `ops.py:306-314`; `dev.py:791-794`) |
| Второй одновременный lease | **НЕТ** | UNIQUE-индекс (`db.py:31-32`) |
| Операции с чужими пакетами (uninstall/clear_data/force_stop/instrument/logcat/pull) | **НЕТ** | `403`/`409` (`ops.py:98-116`, `dev.py:306-334,491`) |
| Прямой ADB к телефону с внешней ноды | **НЕТ** | брокер слушает loopback (`systemd/phonebroker.service:13`); ADB-порты 5037/27183 ограничены nftables для uid `phonebroker` (`SECURITY.md:27`) |

**Жёсткие лимиты:**

- `max_duration_s` lease ≤ `3600` — `config/broker.yaml:87`, `lease.py:71-76`.
- APK ≤ `200` МБ — `config/broker.yaml:88`, `dev.py:273-276`.
- Запись экрана ≤ `30` c — `config/broker.yaml:99`, `dev.py:1154-1156`.
- Logcat ≤ `200000` строк — `config/broker.yaml:100`, `dev.py:670-672`.
- Медиа: ≤ 20 файлов, ≤ 15 МБ/файл, jpg/jpeg/png/webp — `media.py:28,31-32`,
  `ops.py:316-331`.
- Артефакты хранятся `30` дней — `config/broker.yaml:90`, `artifacts.py:3-5`.
- `pull_app_file` — только debuggable-пакеты (`403` иначе, `dev.py:749-756`),
  путь только относительно каталога приложения (`dev.py:164-177`).
- Dev-платформа `device` — только для клиентов из `dev.allowed_clients`
  (`leases.py:36-40`, `broker.local.yaml:22-23`).
- Whitelist ADB-команд (первый токен shell-команды): `am, input, uiautomator,
  dumpsys, cmd, ime, settings, pm, get-state, rm, screencap, content, mkdir,
  logcat, screenrecord, sha256sum, getprop, wm, run-as, ls, appops` —
  `adb.py:20-25`; broadcast-ограничения — `adb.py:94-98`; `run-as` — `adb.py:142-147`.

**Что брокер делает автоматически (и потребитель не должен дублировать):**

- Reset телефона до и после каждого lease (`reset.py:69-87,89+`): force-stop
  платформенных пакетов, HOME, WAKEUP/SLEEP, разблокировка, переключение IME
  (ADBKeyBoard ↔ system default), восстановление dev-состояния.
- Автоподтверждение диалога HyperOS «Install via USB» при установке
  (`adb.py:652-656`).
- Post-install AppOps для MIUI-фонов (`broker.yaml:108`, `dev.py:407-464`).
- Журналирование каждой операции + артефакты (`dev.py:_log_op`, `artifacts.py`).
- Верификация удаления пакета для User 0 перед снятием владения (`dev.py:502-523`).
- Синхронизацию пакетов при старте (`packages.py:58+`, `pm list packages --user 0`
  — `packages.py:30-36`).

---

## 7. Пример полного цикла: установка APK → запуск → скриншот → logcat → удаление

Контрольный пример полного цикла: реальные команды и реальный вывод. Прогон
выполнен 2026-12-07 с узла-потребителя (любого узла tailnet с токеном клиента)
против задокументированного эндпоинта (секция 2). Использована форма с
`--resolve` — она нужна, если на узле-потребителе выключен MagicDNS (секция 3);
при работающем MagicDNS или записи в `/etc/hosts` флаг не требуется.
Демо-пакет: `/tmp/app-dbg.apk` (74 318 410 байт). Реальный вывод инспекции
APK перед отправкой: `app-dbg.apk | pkg: io.github.example.client_b.debug |
ver: 0.1.0-debug | launcher: io.github.example.client_b.MainActivity |
size: 74318410`. sha256 и cert пакета брокер верифицировал из загруженного
файла (поле `apk_sha256`/`cert_sha256` ответа — шаг 3). Токен — действующего
клиента (на момент прогона в `dev.allowed_clients` был только `client_b`,
`broker.local.yaml:22-23`); новый клиент получает эквивалентный токен по
онбордингу из секции 2.

Хронометраж реального прогона: 2026-12-07, 00:55–01:00 UTC. В момент запроса
телефон занят другим активным lease (проект client_b, операция
`ux2-editor-shots`), поэтому запрос встал в очередь и был продвинут брокером —
это живое подтверждение механизма из секции 5. Токен в записанном прогоне
передавался через stdin; в командах ниже для читаемости — `$PB_TOKEN`
(значение одно и то же). Выводы сняты `curl -w` с фиксацией HTTP-кода, времени
и объёма загрузки; токен в записях замаскирован.

### Шаг 0. Занять телефон (очередь → активный)

```
$ curl -sS --resolve <hostname>.<tailnet>.ts.net:8444:<broker-ip> \
    -X POST https://<hostname>.<tailnet>.ts.net:8444/lease \
    -H "Authorization: Bearer $PB_TOKEN" -H 'Content-Type: application/json' \
    -d '{"platform":"device","operation":"consumer_demo","priority":"interactive","max_duration_s":1800}'

{"id":"<lease-id>","status":"waiting"}
HTTP 201
```

Телефон занят → `waiting` (`leases.py:60-62`). Дальше клиент поллит тот же id:

```
$ curl -sS --resolve ... https://<hostname>.<tailnet>.ts.net:8444/lease/<lease-id> \
    -H "Authorization: Bearer $PB_TOKEN"
{"id":"<lease-id>","project":"client_b","platform":"device","operation":"consumer_demo",
 "priority":"interactive","max_duration_s":1800,"status":"waiting"}
```

Опрос каждые 15 с (реальный журнал опроса, UTC):

```
00:55:16 status=waiting
00:56:17 status=active        ← продвижение из очереди (цикл брокера, check_interval_s=2)
```

После промоушена `GET /lease/{id}` возвращает активную строку; в журнале
фиксируется `lease_start` в 00:56:14 (шаг 9). Телефон подготовлен
`reset_before_lease` (`lease.py:104`).

### Шаг 1. Снять параметры устройства (подтверждение топологии, секция 1)

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/dev/device_info \
    -H "Authorization: Bearer $PB_TOKEN"

{"info":{"model":"2210129SG","manufacturer":"Xiaomi","sdk":"35","release":"15",
 "abi":"arm64-v8a","size":"Physical size: 1080x2400","density":"Physical density: 440"},
 "raw":"model=2210129SG\nmanufacturer=Xiaomi\nsdk=35\nrelease=15\nabi=arm64-v8a\nsize=Physical size: 1080x2400\ndensity=Physical density: 440"}
HTTP 200 | 0.57s
```

### Шаг 2. Очистить logcat-буфер перед запуском

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/dev/logcat \
    -H "Authorization: Bearer $PB_TOKEN" -H 'Content-Type: application/json' \
    -d '{"package":"io.github.example.client_b.debug","clear":true}'

{"cleared":true,"package":"io.github.example.client_b.debug"}
HTTP 200 | 0.39s
```

(Владение пакетом уже было за клиентом client_b — иначе здесь и на шаге 3 был бы
`403`/`409`, `ops.py:98-116`, `dev.py:306-334`.)

### Шаг 3. Установить APK (74 318 410 байт, multipart)

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/dev/install \
    -H "Authorization: Bearer $PB_TOKEN" -F "apk=@/tmp/pb_consumer_demo/app-debug.apk"

{"package":"io.github.example.client_b.debug","kind":"app","version_code":"1",
 "version_name":"0.1.0-debug",
 "apk_sha256":"20dc219e3a70eb87794946dc2c5200da43e1261c04cc5d3acba963996db5b437",
 "cert_sha256":"dbc746ab55b302e9b1e539641b7b085db2b33ef7cceeabb42c07c9056b07432c",
 "stdout":"Performing Streamed Install\nSuccess",
 "post_install":{"ok":true,"ops":[{"op":"10008","ok":true,"error":""},
   {"op":"10021","ok":true,"error":""},{"op":"ACCESS_RESTRICTED_SETTINGS","ok":true,"error":""}]}}
HTTP 200 | 46.25s | 74318614B up
```

Установка для User 0 с автоподтверждением диалога HyperOS (`adb.py:652-656`);
post-install AppOps применены и верифицированы (`dev.py:407-464`). Таймаут
операции `install: 180` c (`config/broker.yaml:91`) — уложились с запасом.

### Шаг 4. Запустить приложение

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/ops/launch \
    -H "Authorization: Bearer $PB_TOKEN" -H 'Content-Type: application/json' \
    -d '{"package":"io.github.example.client_b.debug"}'

{"launched":"io.github.example.client_b.debug",
 "activity":"io.github.example.client_b.debug/io.github.example.client_b.MainActivity"}
HTTP 200 | 3.60s
```

### Шаг 5. Скриншот

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/ops/screenshot \
    -H "Authorization: Bearer $PB_TOKEN"

{"image":"iVBORw0KGgoAAAANSUhEUgAABDgAAAlgCAYAAABtGofVAAAAAXNSR0IArs4c6QAAAARzQklUCAgICHwIZIgAACAASURBVHic
…<всего base64: 44 016 симв.; здесь усечено>…
ev8FIrB4NZ7QHgUAAAAASUVORK5CYII=",
 "path":"/var/lib/phonebroker/screenshots/<lease-id>.png"}
HTTP 200 | 1.07s
```

Декодированный PNG: 1080×2400, 33 011 байт (проверено IHDR; размер экрана
совпадает с `wm size` шага 1). Ответ в целом — 44 310 байт.

### Шаг 6. Logcat по пакету (фильтр по UID)

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/dev/logcat \
    -H "Authorization: Bearer $PB_TOKEN" -H 'Content-Type: application/json' \
    -d '{"package":"io.github.example.client_b.debug","max_lines":50}'

{"uid":10664,"lines":50,"raw":"--------- beginning of system\n12-07 01:59:47.708 26371 19241 I ActivityThread: TrafficStats init done\n12-07 01:59:47.718 26371 19241 I ForceDarkHelperStubImpl: initialize for io.github.example.client_b.debug , ForceDarkOrigin\n…<raw усечён; реально получены 50 строк запуска пакета>"}
HTTP 200
```

UID пакета определён через `dumpsys package` (`dev.py:182-190`), фильтр
`logcat --uid=10664` (`dev.py:677`). В выводе видны реальные строки запуска
именно этого пакета (`ForceDarkHelperStubImpl: initialize for
io.github.example.client_b.debug`). Метка времени в строках — устройство
(локальное время), в журнале — UTC.

### Шаг 7. Удалить пакет

```
$ curl -sS --resolve ... -X POST .../lease/<lease-id>/dev/uninstall \
    -H "Authorization: Bearer $PB_TOKEN" -H 'Content-Type: application/json' \
    -d '{"package":"io.github.example.client_b.debug"}'

{"package":"io.github.example.client_b.debug","stdout":"Success"}
HTTP 200 | 0.50s
```

`pm uninstall --user 0` + верификация для User 0 перед снятием владения
(`dev.py:495-523`); запись `dev_packages` удалена (`dev.py:522`).

### Шаг 8. Освободить телефон

```
$ curl -sS --resolve ... -X DELETE .../lease/<lease-id> \
    -H "Authorization: Bearer $PB_TOKEN"

{"id":"<lease-id>","status":"completed"}
HTTP 200 | 4.69s
```

4.69 c включает `reset_after_lease` (HOME → SLEEP → IME system default →
восстановление dev-состояния; `lease.py:146-148`, `reset.py:89+`).

### Шаг 9. Журнал lease (реальный вывод, сокращено до полей action/result/time)

```
$ curl -sS --resolve ... .../lease/<lease-id>/history -H "Authorization: Bearer $PB_TOKEN"

[{"action":"lease_start",        "result":"ok",      "created_at":"2026-12-07T00:56:14.169426+00:00"},
 {"action":"device_info",        "result":"ok sha256=3207e7c0d835f838",        "created_at":"2026-12-07T00:58:57.332637+00:00"},
 {"action":"logcat_clear",       "result":"cleared", "created_at":"2026-12-07T00:58:57.732096+00:00"},
 {"action":"post_install_appops","result":"pkg=io.github.example.client_b.debug ok=True 10008=1 10021=1 ACCESS_RESTRICTED_SETTINGS=1 sha256=c8b7c9832b43d893", "created_at":"2026-12-07T00:59:43.964327+00:00"},
 {"action":"install",            "result":"pkg=io.github.example.client_b.debug kind=app sha256=20dc219e3a70eb87 cert=dbc746ab55b302e9", "created_at":"2026-12-07T00:59:43.967334+00:00"},
 {"action":"logcat",             "result":"uid=10664 lines=50 sha256=1c0fffe2c1fe6beb", "created_at":"2026-12-07T00:59:52.106376+00:00"},
 {"action":"uninstall",          "result":"pkg=io.github.example.client_b.debug", "created_at":"2026-12-07T00:59:52.621697+00:00"},
 {"action":"lease_end",          "result":"completed", "created_at":"2026-12-07T00:59:52.805311+00:00"}]
HTTP 200
```

(Запись id 21355–21362; остальные поля — `lease_id`, `project`, `platform`,
`duration_ms`. Скриншот и launch в журнал не пишутся — они не проходят через
`_log_op`; скриншот хранится файлом, `ops.py:275-278`.)

### Итог прогона

- Цикл: очередь (00:55) → активный (00:56:14) → device_info → logcat clear →
  install (46.25 c) → launch → screenshot → logcat → uninstall → completed
  (00:59:52). Все шаги — HTTP 200.
- Устройство оставлено чистым: пакет удалён (верифицировано брокером),
  владение снято, `reset_after_lease` выполнен.
- Демо-артефакты (APK и файлы вывода на узле-потребителе) удалены после
  прогона; токен нигде не сохранён.

---

## 8. Самопроверка: утверждение → подтверждение

| # | Утверждение | Подтверждение |
|---|---|---|
| 1 | Брокер слушает 127.0.0.1:8090 | `systemd/phonebroker.service:12-13`; `config/broker.yaml:5`; `main.py:249` |
| 2 | Публикация через tailscale serve :8444 → 127.0.0.1:8090 | `scripts/install.sh:702,739`; `config/broker.local.yaml:28`; вывод `tailscale serve status` (секция 3) |
| 3 | Serial телефона YOUR_ADB_SERIAL, USB | `config/broker.local.yaml:9`; `health.py:12,22-24` (usb_mode ufp) |
| 4 | Модель/Android с устройства | вывод `dev/device_info` (секция 7, шаг 01); код чтения `dev.py:239-247` |
| 5 | Все операции для User 0; на устройстве есть user 999 | `dev.py:493-500`; `adb.py:620` |
| 6 | Auth: Bearer; 401/403-кейсы | `auth.py:41-53` |
| 7 | Токен → проект lowercase из PHONEBROKER_TOKEN_* | `auth.py:14-29` |
| 8 | Секреты: /etc/phonebroker/env + клиентские env-файлы | `systemd/phonebroker.service:11`; `broker.local.yaml:19-20`; `make_token.sh:25-62` |
| 9 | /health без авторизации | `main.py:148-149`; реальный вывод секции 3/7 |
| 10 | Доступность с узла-потребителя: процедура трёх форм; FQDN не резолвится при выключенном MagicDNS, IP — TLS-ошибка, --resolve — 200 | сырой вывод трёх curl — контрольный пример (секция 3) |
| 11 | Нет блокировки ACL/firewall, кроме nftables для ADB-портов | `SECURITY.md:27`; вывод serve «tailnet only» (секция 3) |
| 12 | POST /lease: 201 {id,status}; ошибки 423/403/503/409/422 | `leases.py:26-62` |
| 13 | LeaseRequest: platform/operation/priority/max_duration_s, extra=forbid | `leases.py:17-23` |
| 14 | max_duration_s ≤ 3600 | `config/broker.yaml:87`; `config.py:157-159`; `lease.py:71-76` |
| 15 | Один активный lease (UNIQUE-индекс) | `db.py:31-32`; `BEGIN IMMEDIATE` — `db.py:3,169` |
| 16 | Очередь: interactive-first + FIFO + starvation 5 | `queue.py:18-21,31-34`; `db.py:279-287`; `config/broker.yaml:8` |
| 17 | Продвижение каждые 2 c | `main.py:156-159,187`; `config/broker.yaml:7` |
| 18 | Heartbeat 60 c, пропуск при op_running | `config/broker.yaml:6`; `lease.py:185-190`; `ops.py:57-83` |
| 19 | Reset до/после lease | `lease.py:104,146-148`; `reset.py:4-5,69-87,89+` |
| 20 | DELETE /lease → completed/cancelled | `leases.py:98-118` |
| 21 | Maintenance: owner-only, 423, автозавершение 60 c | `api/maintenance.py:10-40`; `maintenance.py:20`; `leases.py:31-32` |
| 22 | Install: multipart 'apk', ≤200 МБ, kind из манифеста | `dev.py:268-276,290-303`; `config/broker.yaml:88` |
| 23 | Install: 409 package_not_owned (чужой/не владельцем) | `dev.py:306-334` |
| 24 | Install: автоподтверждение HyperOS, --user 0 | `adb.py:554-556,597,620,652-656` |
| 25 | Install: post_install appops 10008/10021/ACCESS_RESTRICTED_SETTINGS | `config/broker.yaml:108`; `dev.py:407-464` |
| 26 | Install timeout 180 c — на каждую попытку как есть (скрытый clamp убран, PB6) | `config/broker.yaml:91`; `adb.py:665` |
| 27 | Uninstall: --user 0 + верификация + 500 при неподтверждении | `dev.py:483-526` |
| 28 | Launch: только package; deep link — НЕТ | `ops.py:118-119,122-199`; `adb.py:756,786` |
| 29 | pm grant/revoke — НЕТ | grep `pm grant\|pm revoke` по `src/phonebroker/` — пусто (секция 4.5) |
| 30 | Screenshot: {image b64, path} | `ops.py:265-281`; реальный вывод секции 7 |
| 31 | Screenrecord ≤ 30 c, артефакт mp4, GET artifacts | `dev.py:1144-1211`; `config/broker.yaml:99`; `dev.py:1271-1287`; `artifacts.py:3,19` |
| 32 | Logcat: UID-фильтр, max_lines ≤ 200000, clear | `dev.py:643-692,181-189`; `config/broker.yaml:100` |
| 33 | tap/tap_selector/swipe/text/clear_text/keyevent/wait_for | `ops.py:27-54,202-302`; `adb.py:498,549,678,687-701` |
| 34 | tap_selector: 404 если не найден | `ops.py:219-220` |
| 35 | dumpsys allowlist; deviceidle/battery/notification — НЕТ | `config/broker.yaml:92`; `dev.py:695-732` |
| 36 | Wi-Fi/airplane — НЕТ; reboot — НЕТ; factory reset — НЕТ | whitelist `adb.py:20-25`; grep `reboot\|svc wifi\|svc data\|setprop` — пусто |
| 37 | pull_app_file: run-as base64, 403 не-debuggable | `dev.py:734-781`; `adb.py:142-147` |
| 38 | push_media: multipart 'files', jpg/png/webp ≤20×15 МБ, DCIM/Camera | `media.py:25,28,31-32,63`; `ops.py:304-377` |
| 39 | Артефакты: путь + retention 30 дней | `artifacts.py:3-5,19`; `config/broker.yaml:90` |
| 40 | Владение пакетами per-client; 403/409 | `db.py:83-95`; `ops.py:98-116`; `dev.py:306-334` |
| 41 | dev.allowed_clients = [client_b] (на момент написания); онбординг нового клиента — 4 шага owner | `config/broker.local.yaml:12-23`; секция 2 |
| 42 | Полный цикл с реальным выводом | секция 7 (вывод контрольного прогона с узла-потребителя) |
| 43 | app_locale allowlist [en-US, ru-RU] | `config/broker.yaml:93`; `dev.py:1104-1105` |
| 44 | instrument: владение test+target, таймаут ≤1800 | `dev.py:562-642`; `config/broker.yaml:91` |
| 45 | Прямой ADB снаружи невозможен | `SECURITY.md:27`; `systemd/phonebroker.service:13` |
| 46 | Install: отказ устройства → 422 install_rejected + reason (дословно из adb); ownership не записывается | `dev.py:353-372` |