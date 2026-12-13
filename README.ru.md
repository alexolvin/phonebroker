# PhoneBroker

**Языки:** [English](README.md) | Русский

<p align="left">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue.svg">
</p>

Брокер-сервис ADB для одного телефона. Обеспечивает эксклюзивный доступ к
одному Android-телефону для клиентских проектов через lease/queue API
с токенами на проект, лимитами на площадку и белым списком ADB-операций.

## Возможности

- **Эксклюзивные аренды (lease)** — одна активная аренда за раз; остальные
  запросы встают в очередь с приоритетом (`interactive` | `background`)
  и защитой от голодания.
- **Берер-токены на проект** — у каждого клиентского проекта свой токен
  (`PHONEBROKER_TOKEN_*`); токен владельца отклоняется на проектных эндпоинтах.
- **Лимиты на площадку** — минимальный интервал между арендами и дневной
  лимит, настраиваются по площадкам и приоритетам.
- **Только белый список ADB-операций** — сырого `adb shell` через API нет:
  launch, tap, tap_selector, swipe, text, keyevent, screenshot, ui_dump, wait_for.
- **Режим обслуживания (maintenance)** — владелец приостанавливает весь
  клиентский трафик (`/maintenance/*`) и работает с телефоном напрямую.
- **Защищённая интеграция с хостом** — отдельный системный пользователь
  `phonebroker`, nftables-правила, ограничивающие ADB-порты этим пользователем,
  SSH-демон с forced command на порту 2222 для владельца, systemd-юниты, udev.
- **Синхронизация пакетов площадок** — `make platforms` сопоставляет
  установленные пакеты телефона с площадками по ключевым словам
  и поддерживает привязку в актуальном состоянии.

## Требования

- Linux-хост (проверено на Debian/Ubuntu) с `systemd`, `nftables`, `openssh-server`
- Python 3.12+
- ADB (`adb` в PATH) и один Android-телефон, подключённый по USB с включённым ADB
- `sudo` для установки
- Опционально: Tailscale на хосте — установщик привязывает приватный sshd
  к Tailscale IP, если он доступен; иначе sshd слушает `0.0.0.0`
- Опционально (удобство владельца): Windows-ноутбук с PowerShell 5.1+,
  `scrcpy` и `adb` для доступа к экрану

### Требования к устройству

Keyguard (экран блокировки) телефона должен быть **включён** для работы
механизма разблокировки при старте лиза (`unlock_swipe`). Проверьте:

```bash
adb shell locksettings get-disabled
# Ожидается: false
```

Если вывод `true`, включите keyguard без PIN:

```bash
adb shell locksettings set-disabled false
```

Брокер выполняет свайп (`unlock_swipe`) при старте лиза, чтобы снять
keyguard. Если keyguard отключён, свайп не влияет, и приёмочный тест
T17 (разблокировка при старте лиза) будет падать.

## Быстрый старт

```bash
git clone https://github.com/alexolvin/phonebroker.git
cd phonebroker

# 1. Создайте config/broker.local.yaml (gitignored) с ADB serial телефона
#    (см. `adb devices`):
#      adb:
#        serial: "YOUR_ADB_SERIAL"

# 2. Установка (системный пользователь, udev, nftables, systemd, ADB-ключ,
#    токены, ADBKeyBoard):
sudo make install
# Лог: /tmp/phonebroker-install.log

# 3. На ноутбуке (PowerShell) — SSH config + phone.ps1 + проверка:
#    установщик выведёт точные команды scp + powershell

# 4. Установите приложения площадок на телефон, затем привяжите пакеты:
sudo make platforms
# Лог: /tmp/phonebroker-platforms.log

# 5. Прогоните приёмочные тесты T1–T12:
sudo make acceptance
# Лог: /tmp/phonebroker-acceptance.log
```

Сервис слушает `127.0.0.1:8090`.

## Конфигурация

В репозитории — `config/broker.yaml` с публичными значениями по умолчанию.
Локальные значения, которые не должны попадать в публичный репозиторий
(реальный ADB serial, клиентские проекты, комментарий ключа владельца),
хранятся в **`config/broker.local.yaml`** (gitignored).
`make install` сливает оба файла в `/etc/phonebroker/broker.yaml` —
единственный runtime-источник:

```yaml
# config/broker.local.yaml (gitignored — пример)
adb:
  serial: "YOUR_ADB_SERIAL"
ssh:
  key_comment: "your-key-comment"   # комментарий ключа владельца в authorized_keys
clients:
  client_a:
    env_file: "/path/to/client/project/.env"
```

| Ключ | Назначение | По умолчанию |
|---|---|---|
| `port` | Порт API | `8090` |
| `adb.serial` | ADB serial телефона — **указать в `config/broker.local.yaml`** | `YOUR_ADB_SERIAL` |
| `heartbeat_timeout_s` | Аренда возвращается в очередь, если клиент перестал слать heartbeat | `60` |
| `check_interval_s` | Интервал перепроверки очереди | `2` |
| `starvation_threshold` | Очередная аренда поднимается после N проверок | `5` |
| `platforms.<id>.package` | Пакет, привязанный к площадке | `""` |
| `platforms.<id>.keywords` | Ключевые слова для автоматического сопоставления | `[]` |
| `platforms.<id>.max_duration_s` | Переопределение максимального времени аренды (сек) | `{}` |
| `defaults.background` / `defaults.interactive` | Максимальное время аренды (сек) по приоритету | см. файл |
| `clients.<name>` | Запись на каждый клиентский проект (в локальном конфиге); для каждого генерируется токен | `{}` |
| `data_dir` | SQLite + скриншоты | `/var/lib/phonebroker` |

**Токены.** `make install` генерирует `PHONEBROKER_TOKEN_OWNER` и по одному
`PHONEBROKER_TOKEN_<NAME>` на клиента в `/etc/phonebroker/env`
(root:phonebroker, 640). Ротация одного токена:

```bash
sudo make token PROJECT=client_a
```

### Ограничение частоты

Брокер не ограничивает частоту действий на площадках — это ответственность
клиента. Брокер обеспечивает только: эксклюзивный доступ к телефону (один
активный лиз), приоритетную очередь с защитой от голодания,
`max_duration_s` (лимит длительности лиза) и timeout heartbeat.

## Использование

Все проектные эндпоинты требуют `Authorization: Bearer <токен>`.

```bash
# Запросить аренду (HTTP 201; в теле status "active" или "waiting")
curl -X POST http://127.0.0.1:8090/lease \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"platform":"vinted","operation":"listing","priority":"background","max_duration_s":600}'

# Продлить аренду
curl -X POST http://127.0.0.1:8090/lease/<id>/heartbeat -H "Authorization: Bearer $TOKEN"

# Выполнить операцию из белого списка
curl -X POST http://127.0.0.1:8090/lease/<id>/ops/launch -H "Authorization: Bearer $TOKEN"

# Завершить аренду
curl -X DELETE http://127.0.0.1:8090/lease/<id> -H "Authorization: Bearer $TOKEN"
```

**Эндпоинты (18):**

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/health` | Состояние сервиса и телефона |
| POST | `/lease` | Запрос аренды (201; `status` — `active` или `waiting`) |
| GET | `/lease/{id}` | Статус аренды |
| DELETE | `/lease/{id}` | Завершить активную аренду |
| POST | `/lease/{id}/heartbeat` | Heartbeat |
| GET | `/leases` | Аренды проекта |
| GET | `/lease/{id}/history` | Журнал операций |
| POST | `/maintenance/start` | Начать обслуживание (владелец) |
| POST | `/maintenance/renew` | Продлить обслуживание (владелец) |
| POST | `/maintenance/end` | Завершить обслуживание (владелец) |
| POST | `/lease/{id}/ops/launch` | Запуск: маркетплейс → пакет площадки; dev-лиз → `package` из тела (должен быть во владении) |
| POST | `/lease/{id}/ops/tap` | Тап в `x`,`y` |
| POST | `/lease/{id}/ops/tap_selector` | Тап по UI-селектору |
| POST | `/lease/{id}/ops/swipe` | Свайп `x1,y1 → x2,y2` |
| POST | `/lease/{id}/ops/text` | Ввод текста (Unicode) |
| POST | `/lease/{id}/ops/keyevent` | Отправка keyevent |
| POST | `/lease/{id}/ops/screenshot` | Скриншот (base64) |
| POST | `/lease/{id}/ops/ui_dump` | Dump UI-иерархии |
| POST | `/lease/{id}/ops/wait_for` | Ожидание селектора |

**Управление:**

```bash
sudo make token PROJECT=client_a   # ротация токена
sudo make platform ID=olx_pl PACKAGE=pl.tablica   # привязка пакета
sudo make platform ID=olx_pl PACKAGE=-            # отвязка
sudo make uninstall                # полный откат
```

## Dev-режим

Универсальный dev-режим: любой разрешённый клиент может установить и
тестировать **любой** APK без правки конфигурации брокера. Защита —
через **владение пакетом**: брокер записывает, какой клиент установил
какой пакет; все операции над пакетом доступны только владельцу.

### Конфигурация

```yaml
# config/broker.yaml (публичные значения)
dev:
  lease_platform: device
  allowed_clients: []          # заполняется в broker.local.yaml
  max_lease_s: 3600
  # ... (op_timeouts_s, dumpsys_allow и т.д.)
```

```yaml
# config/broker.local.yaml (gitignored)
dev:
  allowed_clients: [client_b]
```

Без per-platform `dev`-блоков. Без пиннинга сертификатов. Без
`test_package`. Псевдо-платформа `device` — единственная точка входа
для всех dev-клиентов.

### Правила владения пакетами

| Операция | Правило |
|---|---|
| `install` | Любой APK. Пакет, версия, сертификат — из APK. Уже установлен и принадлежит другому клиенту → `409`. Kind определяется по `<instrumentation>` в манифесте |
| `uninstall`, `clear_data`, `force_stop`, `start_timing`, `pull_app_file`, `app_locale`, `logcat`, `dumpsys pkg/…` | Параметр `package` обязателен. Пакет должен принадлежать клиенту → иначе `403`. После `uninstall` владение снимается |
| `instrument` | `test_package` и его `target_package` должны принадлежать клиенту |
| `device_info`, `dumpsys power/window/…`, `push_fixture`, `clear_fixtures`, `screen_timeout`, `media_volume`, `screenrecord` | Без пакета; доступны в любом dev-лизе |
| Конец лиза | force-stop всех пакетов клиента + восстановление настроек |

### Операции

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/lease/{id}/dev/device_info` | Модель, SDK, размер экрана |
| POST | `/lease/{id}/dev/install` | Установка APK (multipart `apk`) |
| POST | `/lease/{id}/dev/uninstall` | `{"package": "…"}` |
| POST | `/lease/{id}/dev/clear_data` | `{"package": "…"}` → `pm clear` |
| POST | `/lease/{id}/dev/force_stop` | `{"package": "…"}` |
| POST | `/lease/{id}/dev/instrument` | `{"test_package": "…", "class_path"?}` |
| POST | `/lease/{id}/dev/logcat` | `{"package": "…", "since_utc"?}` |
| POST | `/lease/{id}/dev/dumpsys` | `{"service": "…", "package"?}` |
| POST | `/lease/{id}/dev/pull_app_file` | `{"package": "…", "path": "files/…"}` |
| POST | `/lease/{id}/dev/push_fixture` | multipart `file`, `kind`, `name` |
| POST | `/lease/{id}/dev/clear_fixtures` | Удаление fixtures + MediaStore |
| POST | `/lease/{id}/dev/screen_timeout` | `{"ms": …}` — также сохраняет и отключает `stay_on_while_plugged_in` на время лиза (восстанавливается в конце лиза), чтобы экран реально гас при подключённом зарядке |
| POST | `/lease/{id}/dev/media_volume` | `{"index": …}` |
| POST | `/lease/{id}/dev/app_locale` | `{"package": "…", "locale": "…"}` |
| POST | `/lease/{id}/dev/screenrecord` | `{"seconds": …}` → MP4 |
| POST | `/lease/{id}/dev/start_timing` | `{"package": "…"}` → cold-start ms |
| GET | `/lease/{id}/dev/artifacts` | Список артефактов |
| GET | `/lease/{id}/dev/artifacts/{name}` | Загрузка артефакта |

### MIUI / HyperOS: фоновый запуск, AppOps (`post_install_appops`)

На устройствах Xiaomi / HyperOS instrumented UI-тесты, которые показывают
всплывающее окно в фоне, блокируются, пока для приложения не разрешены две
группы AppOps: «Отображать всплывающие окна в фоновом режиме» и «Автозапуск».
Переключение этих тумблеров меняет три AppOps, которые **теряются при каждой
переустановке** (свежая установка снова `ignore`/`default`), и которые система
асинхронно **пересоздаёт сразу после установки** (немедленный `set` сбрасывается
обратно).

Поэтому после каждой успешной установки `kind=app` брокер автоматически
устанавливает op-ы из `dev.post_install_appops` в `allow` — после короткой
выдержки, с read-back проверкой и повтором — и возвращает результат в поле
`post_install` ответа установки и в журнал операций:

```json
"post_install": {
  "ok": true,
  "ops": [ {"op": "10008", "ok": true, "error": ""}, … ]
}
```

Список op-ов по умолчанию для эталонного устройства Xiaomi (`10008` =
всплывающие окна в фоне, `10021` = автозапуск):

```yaml
dev:
  post_install_appops:
    - "10008"
    - "10021"
    - "ACCESS_RESTRICTED_SETTINGS"
```

Полный эксперимент (дифф AppOps, причинность deny/allow, как устанавливать и
сбрасывать) — в `docs/miui_background_start.md`. Список живёт в конфиге,
поэтому настраивается под устройство: на не-Xiaomi устройстве поставьте `[]`,
чтобы пропустить post-install шаг.

### `pull_app_file`: package приложения vs `.test`-package

`pull_app_file` читает файл из приватного data-каталога приложения через
`run-as`, который работает только для **debuggable**-сборки:

- **package приложения** (ваша `…debug`-сборка, debuggable) → работает
  (`200`, возвращает файл). Неправильный/несуществующий путь → `500`.
- **`.test`-package** (androidTest-APK — release-сборка, не debuggable) → `403`
  с понятным detail («not debuggable»). Это ожидаемо — тестовый APK не
  приложение; тяните файл из package приложения.

### Пример: curl-сессия

```bash
# Создать dev-лиз (platform всегда "device")
LEASE=$(curl -s -X POST http://127.0.0.1:8090/lease \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"platform":"device","operation":"install","priority":"interactive","max_duration_s":3600}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")

# Установить APK (kind определяется автоматически)
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/install" \
  -H "Authorization: Bearer $TOKEN" -F apk=@app-debug.apk

# Запустить приложение. Точка запуска одна (ops/launch): для dev-лиза
# передаётся `package`, который вы установили, — он принадлежит вам, поэтому
# его можно запускать из любого вашего dev-лиза (владение по клиенту, не по лизу).
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/ops/launch" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"package":"com.example.myapp.debug"}'

# Запустить instrument-тесты
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/instrument" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"test_package":"com.example.myapp.debug.test"}'

# Очистить данные приложения
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/dev/clear_data" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"package":"com.example.myapp.debug"}'

# Завершить лиз
curl -X DELETE "http://127.0.0.1:8090/lease/$LEASE" -H "Authorization: Bearer $TOKEN"
```

### Долгий тап (press-and-hold)

Используйте `ops/swipe` с одинаковыми координатами начала и конца
и параметром `duration_ms`:

```bash
curl -X POST "http://127.0.0.1:8090/lease/$LEASE/ops/swipe" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"x1":540,"y1":1200,"x2":540,"y2":1200,"duration_ms":800}'
```

## Удалённый доступ

Если `remote.tailscale_serve_https_port` задан (в `config/broker.local.yaml`
или `config/broker.yaml`), `make install` публикует API брокера через
Tailscale HTTPS:

```yaml
# config/broker.local.yaml
remote:
  tailscale_serve_https_port: 8444
```

Установщик выполняет:

```bash
tailscale serve --bg --https=8444 http://127.0.0.1:8090
```

После установки API доступен с любой машины в Tailscale:

```bash
curl https://<hostname>.<tailnet>.ts.net:8444/health
```

`make uninstall` снимает публикацию (`tailscale serve --https=8444 off`).
Порт не должен быть занят другой записью `tailscale serve`; иначе
установщик завершается ошибкой с выводом `serve status`.

## Операции

### Доступ владельца (ярлык «Телефон»)

Владелец работает с телефоном напрямую через режим обслуживания,
с Windows-ноутбука:

1. **Разовая настройка.** `make install` выводит команду scp, копирующую
   `tools/windows/update-phone.ps1` в `C:\Tools\phone\` на ноутбуке.
   Затем один раз в PowerShell:
   ```powershell
   .\update-phone.ps1 -Serial <adb-serial>
   ```
   Обновляет SSH-конфиг (`Host phone`: `User phonebroker`, `Port 2222`),
   перегенерирует `C:\Tools\phone\phone.ps1` и запускает проверку T11.
   Создайте ярлык на рабочем столе (например «Телефон»), запускающий
   `C:\Tools\phone\phone.ps1`.
2. **Ежедневное использование.** Двойной клик по ярлыку: SSH-сессия
   (forced command) включает режим обслуживания и ADB-туннель
   (5038 → 5037), scrcpy открывает экран телефона. Закрытие окна scrcpy
   завершает обслуживание — телефон сбрасывается, пакеты площадок
   синхронизируются (при изменениях показывается окно сводки).

### Добавление площадки

- **Автоматически.** При каждом завершении обслуживания установленные
  пакеты телефона сопоставляются с настроенными площадками по ключевым
  словам, привязка обновляется.
- **Вручную.**
  ```bash
  sudo make platforms                             # скан + привязка всех
  sudo make platform ID=olx_pl PACKAGE=pl.tablica # привязать одну
  sudo make platform ID=olx_pl PACKAGE=-          # отвязать
  ```

### Подключение проекта-клиента

1. Добавьте запись в `config/broker.local.yaml`:
   ```yaml
   clients:
     client_b:
       env_file: "/path/to/client_b/.env"
   ```
2. Повторно выполните `sudo make install` (локальный конфиг снова
   сливается в `/etc/phonebroker/broker.yaml`).
3. Сгенерируйте токен:
   ```bash
   sudo make token PROJECT=client_b
   ```
   `PHONEBROKER_TOKEN_CLIENT_B` записывается в `/etc/phonebroker/env`
   и в `.env` клиента, сервис перезапускается.

### Обновление

```bash
sudo make install   # идемпотентно — пересливает конфиг, обновляет юниты и скрипты
```

На ноутбуке повторно выполните `update-phone.ps1 -Serial <adb-serial>`,
чтобы обновить SSH-конфиг и `phone.ps1`.

### Откат

```bash
sudo make uninstall
```

Останавливает и удаляет systemd-юниты и nftables-таблицу, восстанавливает
udev (`GROUP=plugdev`) и пользовательский ADB, возвращает исходный SSH-ключ,
удаляет `/etc/phonebroker`, `/opt/phonebroker`, `/var/lib/phonebroker`
и пользователя `phonebroker`. Лог: `/tmp/phonebroker-uninstall.log`.

## Структура проекта

```text
config/           значения по умолчанию broker.yaml, sshd_config, карта токенов
scripts/          install/uninstall, привязка площадок, проверки, pre-commit hook
src/phonebroker/  FastAPI-приложение: api/, lease, queue, adb, maintenance, packages
systemd/          phonebroker, phonebroker-adb, phonebroker-sshd, phonebroker-nft
tests/            юнит-тесты + приёмочная серия T1–T12
tools/windows/    настройка ноутбука владельца (PowerShell)
```

## Тестирование

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

make test        # юнит-тесты
make gates       # проверки hardcode / secrets / powershell / adb-usage + shellcheck
make acceptance  # T1–T12 против установленной системы (нужен телефон)
```

## Безопасность

В репозитории нет секретов; токены хранятся в `/etc/phonebroker/env`
(root:phonebroker, 640) и резолвятся во время выполнения.
Реальный ADB serial, клиентские проекты и комментарий ключа владельца —
в gitignored `config/broker.local.yaml`.
ADB-порты (5037, 27183) ограничены nftables пользователем `phonebroker`.
Сообщать об уязвимостях — через [SECURITY.md](SECURITY.md).

## Участие

См. [CONTRIBUTING.md](CONTRIBUTING.md).

## Лицензия

Проект распространяется по лицензии MIT. Текст лицензии: [LICENSE](LICENSE).
