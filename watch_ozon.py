import argparse
import hashlib
import html
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
import uiautomator2 as u2
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from requests.exceptions import RequestException
from urllib3.util.retry import Retry

SCRIPT_DIR = Path(__file__).resolve().parent
ENV_FILE = SCRIPT_DIR / ".env"
load_dotenv(ENV_FILE, override=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_API_BASE_URL = os.getenv("TELEGRAM_API_BASE_URL", "https://api.telegram.org")
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()
TELEGRAM_API_BASE_URLS = os.getenv("TELEGRAM_API_BASE_URLS", "").strip()
TELEGRAM_PROXIES = os.getenv("TELEGRAM_PROXIES", "").strip()

PRIORITY_WAREHOUSES = [
    "ТСЦ Кубань",
    "Краснодар Подсолнечная",
    "Краснодар Подсолнечная 2",
    "Краснодар Подсолнечная ФБС",
]
HIGH_PRIORITY_WAREHOUSES = [
    warehouse
    for warehouse in [
        item.strip()
        for item in os.getenv("HIGH_PRIORITY_WAREHOUSES", "ТСЦ Кубань").split(",")
    ]
    if warehouse
]
# Process keywords define which operation names are worth monitoring at all.
INTERESTING_PROCESS_KEYWORDS = [
    keyword
    for keyword in [
        item.strip()
        for item in os.getenv(
            "INTERESTING_PROCESS_KEYWORDS",
            "не профиль,Сортировка крупного товара,Сортировка мелкого товара",
        ).split(",")
    ]
    if keyword
]
# Priority keywords define which process names should win when several
# interesting processes match the same card.
PROCESS_PRIORITY_KEYWORDS = [
    keyword
    for keyword in [
        item.strip()
        for item in os.getenv(
            "PROCESS_PRIORITY_KEYWORDS",
            "не профиль,Сортировка крупного товара,Сортировка мелкого товара",
        ).split(",")
    ]
    if keyword
]
SPECIAL_POSITION_KEYWORDS = [
    keyword
    for keyword in [
        item.strip()
        for item in os.getenv("SPECIAL_POSITION_KEYWORDS", "не профиль").split(",")
    ]
    if keyword
]

HOT_SECTION_MARKER = "Горячие записи"
CHECK_EVERY_SEC = int(os.getenv("CHECK_EVERY_SEC", "20"))
SWIPE_DURATION_MS = int(os.getenv("SWIPE_DURATION_MS", "600"))
SWIPE_PAUSE_SEC = 3
PAIR_LOOKAHEAD = 2
REQUEST_TIMEOUT_SEC = int(os.getenv("REQUEST_TIMEOUT_SEC", "15"))
MONITOR_FEED_DEPTH = int(os.getenv("MONITOR_FEED_DEPTH", "4"))
INTERESTING_SHIFT_RANGES = [
    item.strip()
    for item in os.getenv(
        "INTERESTING_SHIFT_RANGES",
        "08:00-20:00,09:00-21:00",
    ).split(",")
    if item.strip()
]
SEND_STARTUP_NOTIFICATION = os.getenv("SEND_STARTUP_NOTIFICATION", "0").strip() == "1"
SEND_DEVICE_STATUS_NOTIFICATIONS = (
    os.getenv("SEND_DEVICE_STATUS_NOTIFICATIONS", "0").strip() == "1"
)
TELEGRAM_CONNECT_TIMEOUT_SEC = float(
    os.getenv("TELEGRAM_CONNECT_TIMEOUT_SEC", str(min(REQUEST_TIMEOUT_SEC, 5)))
)
TELEGRAM_READ_TIMEOUT_SEC = float(
    os.getenv("TELEGRAM_READ_TIMEOUT_SEC", str(max(REQUEST_TIMEOUT_SEC, 15)))
)
TELEGRAM_RETRIES = int(os.getenv("TELEGRAM_RETRIES", "3"))
TELEGRAM_POLL_TIMEOUT_SEC = int(os.getenv("TELEGRAM_POLL_TIMEOUT_SEC", "30"))
TELEGRAM_UPDATES_OFFSET_FILE = Path(
    os.getenv(
        "TELEGRAM_UPDATES_OFFSET_FILE",
        str(Path(__file__).with_name("watch_ozon.telegram_offset")),
    )
)
SENT_CACHE_FILE = Path(
    os.getenv(
        "SENT_CACHE_FILE",
        str(Path(__file__).with_name("watch_ozon.sent_cache.json")),
    )
)
ALERT_STATE_FILE = Path(
    os.getenv(
        "ALERT_STATE_FILE",
        str(Path(__file__).with_name("watch_ozon.alert_state.json")),
    )
)
TELEGRAM_REQUIRE_PROXY = os.getenv("TELEGRAM_REQUIRE_PROXY", "0").strip() == "1"
TELEGRAM_MESSAGE_LIMIT = int(os.getenv("TELEGRAM_MESSAGE_LIMIT", "4000"))
ADB_CONNECT_ENDPOINTS = [
    item.strip()
    for item in os.getenv(
        "ADB_CONNECT_ENDPOINTS",
        "127.0.0.1:7555,127.0.0.1:16384,127.0.0.1:21503,127.0.0.1:7556",
    ).split(",")
    if item.strip()
]
RECONNECT_RETRY_SEC = int(os.getenv("RECONNECT_RETRY_SEC", "10"))
EMULATOR_READY_WAIT_SEC = int(os.getenv("EMULATOR_READY_WAIT_SEC", "90"))
SENT_CACHE_TTL_SEC = int(os.getenv("SENT_CACHE_TTL_SEC", str(3 * 24 * 60 * 60)))
ADB_PATH = Path(__file__).with_name(
    "adb.exe" if sys.platform == "win32" else "adb"
)

d = None
sent_cache = {}
emulator_down_reported = False
_telegram_session = None
_telegram_session_lock = threading.Lock()
_sent_cache_lock = threading.Lock()
_emulator_state_lock = threading.Lock()
_adb_serial_cache: str | None = None
_adb_serial_lock = threading.Lock()
device_io_lock = threading.RLock()
alert_mode_lock = threading.RLock()
active_alert_priorities = {
    int(item.strip())
    for item in os.getenv("ACTIVE_ALERT_PRIORITIES", "1,2,3").split(",")
    if item.strip().isdigit()
}

BOT_COMMANDS = {
    "/start": "menu",
    "/menu": "menu",
    "меню": "menu",
    "/help": "help",
    "помощь": "help",
    "/status": "status",
    "статус": "status",
    "/scan": "scan",
    "проверить смены": "scan",
    "проверить сигналы": "scan",
    "проверить сейчас": "scan",
    "/hot": "hot",
    "горячие смены": "hot",
    "/priority": "priority",
    "приоритетные смены": "priority",
    "/test": "test",
    "тест telegram": "test",
    "/all": "alerts_all",
    "все сигналы": "alerts_all",
    "/signal1": "alerts_1",
    "только #1": "alerts_1",
    "/signal2": "alerts_2",
    "только #2": "alerts_2",
    "/signal3": "alerts_3",
    "только #3": "alerts_3",
    "/signals": "signals",
    "сигналы": "signals",
}

MAIN_MENU_KEYBOARD = {
    "keyboard": [
        [{"text": "Все сигналы"}, {"text": "Только #1"}],
        [{"text": "Только #2"}, {"text": "Только #3"}],
        [{"text": "Сигналы"}, {"text": "Статус"}],
        [{"text": "Помощь"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}


def configure_console():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")


def normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = normalized.replace("\u00a0", " ").replace("\u202f", " ")
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip().lower()


class DeviceUnavailableError(RuntimeError):
    pass


NORMALIZED_WAREHOUSES = [
    {
        "name": warehouse,
        "name_norm": normalize_text(warehouse),
        "priority": index + 1,
    }
    for index, warehouse in enumerate(PRIORITY_WAREHOUSES)
]
NORMALIZED_HIGH_PRIORITY_WAREHOUSES = [
    normalize_text(warehouse) for warehouse in HIGH_PRIORITY_WAREHOUSES
]

NORMALIZED_SPECIAL_POSITION_KEYWORDS = [
    normalize_text(keyword) for keyword in SPECIAL_POSITION_KEYWORDS
]
NORMALIZED_INTERESTING_PROCESS_KEYWORDS = [
    normalize_text(keyword) for keyword in INTERESTING_PROCESS_KEYWORDS
]
NORMALIZED_PROCESS_PRIORITY_KEYWORDS = [
    normalize_text(keyword) for keyword in PROCESS_PRIORITY_KEYWORDS
]


def telegram_configured() -> bool:
    return bool(TELEGRAM_TOKEN and CHAT_ID)


def split_env_list(value: str) -> list[str]:
    parts = [item.strip() for item in re.split(r"[,\r\n;]+", value or "")]
    return [item for item in parts if item]


def unique_preserve_order(items: list[str]) -> list[str]:
    seen = set()
    result = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def get_telegram_api_bases() -> list[str]:
    bases = split_env_list(TELEGRAM_API_BASE_URLS)
    if TELEGRAM_API_BASE_URL:
        bases.insert(0, TELEGRAM_API_BASE_URL)
    return unique_preserve_order([base.rstrip("/") for base in bases if base.strip()])


def expand_proxy_candidate(proxy_url: str) -> list[str]:
    if not proxy_url:
        return []

    variants = [proxy_url]
    if proxy_url.startswith("socks5://"):
        variants.insert(0, "socks5h://" + proxy_url.removeprefix("socks5://"))
    return unique_preserve_order(variants)


def get_telegram_proxy_candidates() -> list[str | None]:
    proxies: list[str | None] = []

    for value in split_env_list(TELEGRAM_PROXIES):
        proxies.extend(expand_proxy_candidate(value))

    if TELEGRAM_PROXY:
        proxies.extend(expand_proxy_candidate(TELEGRAM_PROXY))

    has_explicit_proxy = bool(proxies)
    if not (TELEGRAM_REQUIRE_PROXY and has_explicit_proxy):
        proxies.append(None)
    return unique_preserve_order(proxies)


def build_request_proxies(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def create_telegram_session() -> requests.Session:
    session = requests.Session()
    # Один лимит ретраев на запрос: цикл по base_url/proxy в telegram_api
    # сам по себе делает несколько попыток, нет смысла раздувать их ещё и тут.
    retry = Retry(
        total=1,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=None,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def get_telegram_session() -> requests.Session:
    global _telegram_session
    with _telegram_session_lock:
        if _telegram_session is None:
            _telegram_session = create_telegram_session()
    return _telegram_session


def telegram_delivery_targets() -> list[dict[str, str | None]]:
    targets = []
    for base_url in get_telegram_api_bases():
        for proxy_url in get_telegram_proxy_candidates():
            targets.append({"base_url": base_url, "proxy": proxy_url})
    return targets


def describe_proxy(proxy_url: str | None) -> str:
    return proxy_url or "direct"


def telegram_api(
    method: str,
    *,
    http_method: str = "GET",
    params: dict | None = None,
    json_payload: dict | None = None,
    timeout_override: tuple[float, float] | None = None,
):
    if not telegram_configured():
        raise RuntimeError(
            "Telegram не настроен: задайте TELEGRAM_TOKEN и TELEGRAM_CHAT_ID"
        )

    session = get_telegram_session()
    errors = []

    # requests.Session потокобезопасна; держать lock на весь HTTP-запрос
    # нельзя — это сериализовало бы поток мониторинга с long-poll меню.
    for target in telegram_delivery_targets():
        base_url = target["base_url"]
        proxy_url = target["proxy"]
        url = f"{base_url}/bot{TELEGRAM_TOKEN}/{method}"

        try:
            response = session.request(
                http_method,
                url,
                params=params,
                json=json_payload,
                proxies=build_request_proxies(proxy_url),
                timeout=timeout_override
                or (TELEGRAM_CONNECT_TIMEOUT_SEC, TELEGRAM_READ_TIMEOUT_SEC),
            )
            try:
                payload = response.json()
            except ValueError:
                payload = None

            if not response.ok:
                body = payload if payload is not None else response.text
                errors.append(
                    f"{base_url} via {describe_proxy(proxy_url)} -> HTTP {response.status_code}: {body}"
                )
                continue

            if isinstance(payload, dict) and not payload.get("ok", False):
                errors.append(
                    f"{base_url} via {describe_proxy(proxy_url)} -> Telegram error: {payload}"
                )
                continue

            return payload
        except RequestException as error:
            errors.append(f"{base_url} via {describe_proxy(proxy_url)} -> {error}")

    error_text = "\n".join(f"- {item}" for item in errors) or "- нет доступных способов доставки"
    raise RuntimeError(f"Не удалось доставить запрос в Telegram:\n{error_text}")


def send_tg_message(
    text: str,
    *,
    reply_markup: dict | None = None,
    disable_web_page_preview: bool = True,
    disable_notification: bool = False,
):
    responses = []
    chunks = split_telegram_text(text)
    for index, chunk in enumerate(chunks):
        payload = {
            "chat_id": CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": disable_web_page_preview,
            "disable_notification": disable_notification,
        }
        if reply_markup is not None and index == len(chunks) - 1:
            payload["reply_markup"] = reply_markup

        responses.append(
            telegram_api(
                "sendMessage",
                http_method="POST",
                json_payload=payload,
            )
        )

    return responses[0] if len(responses) == 1 else responses


def send_tg(text: str):
    return send_tg_message(text)


def send_tg_safe(text: str):
    try:
        send_tg(text)
    except Exception as error:
        log.warning("Не удалось отправить Telegram-уведомление: %s", error)


def send_tg_quiet(text: str, *, reply_markup: dict | None = None):
    return send_tg_message(
        text,
        reply_markup=reply_markup,
        disable_notification=True,
    )


def split_telegram_text(text: str) -> list[str]:
    if len(text) <= TELEGRAM_MESSAGE_LIMIT:
        return [text]

    chunks = []
    current_lines = []
    current_length = 0

    for line in text.splitlines():
        extra_length = len(line) + (1 if current_lines else 0)
        if current_lines and current_length + extra_length > TELEGRAM_MESSAGE_LIMIT:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_length = len(line)
            continue

        if len(line) > TELEGRAM_MESSAGE_LIMIT:
            if current_lines:
                chunks.append("\n".join(current_lines))
                current_lines = []
                current_length = 0
            for start in range(0, len(line), TELEGRAM_MESSAGE_LIMIT):
                chunks.append(line[start : start + TELEGRAM_MESSAGE_LIMIT])
            continue

        current_lines.append(line)
        current_length += extra_length

    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks


def print_json_block(title: str, payload):
    print(title)
    print("-" * len(title))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print()


def debug_telegram():
    if not telegram_configured():
        print(
            "Telegram не настроен: задайте TELEGRAM_TOKEN и TELEGRAM_CHAT_ID в .env"
        )
        return
    print(f"CHAT_ID: {CHAT_ID}")
    token_preview = (
        f"{TELEGRAM_TOKEN[:8]}...{TELEGRAM_TOKEN[-4:]}"
        if len(TELEGRAM_TOKEN) > 12
        else "***"
    )
    print(f"Токен: {token_preview}")
    print("Telegram API endpoints:")
    for base_url in get_telegram_api_bases():
        print(f"- {base_url}")
    print("Маршруты доставки:")
    for target in telegram_delivery_targets():
        print(f"- {target['base_url']} via {describe_proxy(target['proxy'])}")
    print()

    me_payload = telegram_api("getMe")
    print_json_block("getMe", me_payload)

    try:
        chat_payload = telegram_api("getChat", params={"chat_id": CHAT_ID})
        print_json_block("getChat", chat_payload)
    except Exception as error:
        print(f"getChat: ошибка: {error}")
        print()

    updates_payload = telegram_api("getUpdates", params={"limit": 5})
    print_json_block("getUpdates", updates_payload)


def menu_text() -> str:
    return (
        "Ozon Job Monitor\n\n"
        "Бот сам тихо следит за сменами и пишет только когда найдена нужная смена.\n\n"
        "Что делают кнопки:\n"
        "Все сигналы — включить сразу сигналы #1, #2 и #3.\n"
        "Только #1 — ловить только дневной 'не профиль' на любом складе.\n"
        "Только #2 — ловить только дневные смены на ТСЦ Кубань.\n"
        "Только #3 — ловить только дневной 'не профиль' на ТСЦ Кубань.\n"
        "Сигналы — показать правила сигналов и что сейчас включено.\n"
        "Статус — показать, жив ли мониторинг и подключен ли эмулятор.\n"
        "Помощь — открыть это объяснение ещё раз.\n\n"
        f"Сейчас активно: {active_alerts_text()}"
    )


def help_text() -> str:
    return (
        "Как пользоваться ботом:\n"
        "1. Выберите режим кнопкой: Все сигналы, Только #1, Только #2 или Только #3.\n"
        "2. Дальше бот молчит и ждёт подходящую смену.\n"
        "3. Когда нужная смена найдена, бот присылает уведомление.\n\n"
        "Что значат сигналы:\n"
        f"#1 - {', '.join(SPECIAL_POSITION_KEYWORDS)} на любом складе, только днём.\n"
        f"#2 - {', '.join(HIGH_PRIORITY_WAREHOUSES)} с любым процессом, только днём.\n"
        f"#3 - {', '.join(SPECIAL_POSITION_KEYWORDS)} на {', '.join(HIGH_PRIORITY_WAREHOUSES)}, только днём.\n\n"
        "Команды бота:\n"
        "/menu - показать меню\n"
        "/signals - показать активные сигналы\n"
        "/all - включить сигналы #1, #2 и #3\n"
        "/signal1 - оставить только сигнал #1\n"
        "/signal2 - оставить только сигнал #2\n"
        "/signal3 - оставить только сигнал #3\n"
        "/status - состояние подключения\n"
        "/scan - вручную проверить только подходящие сигналы\n"
        "/test - тихая проверка Telegram"
    )


def active_alert_priorities_sorted() -> list[int]:
    with alert_mode_lock:
        return sorted(priority for priority in active_alert_priorities if priority in {1, 2, 3})


def is_alert_enabled(priority: int | None) -> bool:
    if priority is None:
        return False
    with alert_mode_lock:
        return priority in active_alert_priorities


def active_alerts_text() -> str:
    priorities = active_alert_priorities_sorted()
    if priorities == [1, 2, 3]:
        return "Все сигналы (#1, #2, #3)"
    if not priorities:
        return "Сигналы выключены"
    return "Активные сигналы: " + ", ".join(f"#{priority}" for priority in priorities)


def _save_alert_state_locked():
    # alert_mode_lock должен быть взят вызывающей стороной.
    try:
        tmp = ALERT_STATE_FILE.with_suffix(ALERT_STATE_FILE.suffix + ".tmp")
        payload = {"priorities": sorted(active_alert_priorities)}
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, ALERT_STATE_FILE)
    except Exception as error:
        log.warning("Не удалось сохранить состояние сигналов: %s", error)


def load_alert_state():
    try:
        raw = ALERT_STATE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except Exception as error:
        log.warning("Не удалось прочитать состояние сигналов: %s", error)
        return

    try:
        data = json.loads(raw)
    except ValueError as error:
        log.warning("Состояние сигналов содержит невалидный JSON: %s", error)
        return

    if not isinstance(data, dict):
        return
    raw_priorities = data.get("priorities")
    if not isinstance(raw_priorities, list):
        return

    parsed: set[int] = set()
    for item in raw_priorities:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value in {1, 2, 3}:
            parsed.add(value)

    with alert_mode_lock:
        active_alert_priorities.clear()
        active_alert_priorities.update(parsed)


def set_active_alert_priorities(priorities: set[int]):
    with alert_mode_lock:
        active_alert_priorities.clear()
        active_alert_priorities.update(priority for priority in priorities if priority in {1, 2, 3})
        _save_alert_state_locked()


def signal_rules_text() -> str:
    return (
        "Сигналы мониторинга:\n"
        f"#1 - {', '.join(SPECIAL_POSITION_KEYWORDS)} на любом складе\n"
        f"#2 - {', '.join(HIGH_PRIORITY_WAREHOUSES)} с любым процессом\n"
        f"#3 - {', '.join(SPECIAL_POSITION_KEYWORDS)} на {', '.join(HIGH_PRIORITY_WAREHOUSES)}\n\n"
        f"Сейчас активно: {active_alerts_text()}"
    )


def ensure_device():
    global d
    if d is None:
        try:
            serial = ensure_adb_device()
            d = u2.connect(serial)
        except Exception as error:
            raise DeviceUnavailableError(str(error)) from error
    return d


def reset_device_connection():
    global d
    d = None
    invalidate_adb_serial()


def adb_cli_path() -> str:
    return str(ADB_PATH if ADB_PATH.exists() else "adb")


def adb_base_command() -> list[str]:
    return [adb_cli_path()]


def list_adb_devices() -> list[str]:
    try:
        result = subprocess.run(
            adb_base_command() + ["devices"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except Exception:
        return []

    devices = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices attached"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def try_adb_connect(endpoint: str):
    subprocess.run(
        adb_base_command() + ["connect", endpoint],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )


def invalidate_adb_serial():
    global _adb_serial_cache
    with _adb_serial_lock:
        _adb_serial_cache = None


def _resolve_adb_serial() -> str:
    preferred_serial = os.getenv("ANDROID_SERIAL", "").strip()
    devices = list_adb_devices()
    if preferred_serial and preferred_serial in devices:
        return preferred_serial

    if preferred_serial:
        try_adb_connect(preferred_serial)
        devices = list_adb_devices()
        if preferred_serial in devices:
            return preferred_serial

    for endpoint in ADB_CONNECT_ENDPOINTS:
        try_adb_connect(endpoint)
        devices = list_adb_devices()
        if preferred_serial and preferred_serial in devices:
            return preferred_serial
        if devices and not preferred_serial:
            return devices[0]

    if devices and not preferred_serial:
        return devices[0]

    if preferred_serial:
        raise DeviceUnavailableError(
            f"ADB не видит указанный android device/emulator: {preferred_serial}"
        )
    raise DeviceUnavailableError("ADB не видит android device/emulator")


def ensure_adb_device():
    global _adb_serial_cache
    with _adb_serial_lock:
        if _adb_serial_cache:
            return _adb_serial_cache
    serial = _resolve_adb_serial()
    with _adb_serial_lock:
        _adb_serial_cache = serial
    return serial


def reconnect_device():
    global d
    reset_device_connection()
    serial = ensure_adb_device()
    try:
        connected = u2.connect(serial)
    except Exception:
        connected = u2.connect()

    d = connected
    d.window_size()
    return d


def wait_for_device():
    deadline = time.time() + EMULATOR_READY_WAIT_SEC
    last_error = None

    while time.time() < deadline:
        try:
            device = reconnect_device()
            return device
        except Exception as error:
            last_error = error
            log.warning("Ожидаю эмулятор: %s", error)
            time.sleep(RECONNECT_RETRY_SEC)

    raise RuntimeError(
        f"Не удалось дождаться эмулятора за {EMULATOR_READY_WAIT_SEC} сек: {last_error}"
    )


def adb_command(*args: str) -> list[str]:
    serial = ensure_adb_device()
    command = [adb_cli_path()]
    if serial:
        command.extend(["-s", serial])
    command.extend(args)
    return command


def run_adb_command(*args: str, timeout: int = 15, retries: int = 1):
    last_error = None

    for attempt in range(retries + 1):
        try:
            return subprocess.run(
                adb_command(*args),
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, DeviceUnavailableError) as error:
            last_error = error
            reset_device_connection()
            try:
                wait_for_device()
            except Exception:
                pass
            if attempt < retries:
                time.sleep(1)

    if isinstance(last_error, subprocess.CalledProcessError):
        stderr_text = (last_error.stderr or "").strip()
        stdout_text = (last_error.stdout or "").strip()
        details = stderr_text or stdout_text or str(last_error)
        raise DeviceUnavailableError(f"ADB команда завершилась ошибкой: {details}")

    raise DeviceUnavailableError(str(last_error))


def swipe_via_uiautomator2(
    x: int,
    start_y: int,
    end_y: int,
    *,
    duration_ms: int,
):
    device = ensure_device()
    # Fallback for emulator builds where `adb shell input swipe` is blocked
    # by INJECT_EVENTS permission restrictions.
    duration_sec = max(duration_ms / 1000, 0.05)
    device.swipe(x, start_y, x, end_y, duration=duration_sec)


def refresh_screen(reverse: bool = False):
    device = ensure_device()
    width, height = device.window_size()
    x = width // 2
    if reverse:
        start_y = int(height * 0.33)
        end_y = int(height * 0.82)
    else:
        start_y = int(height * 0.82)
        end_y = int(height * 0.33)
    try:
        run_adb_command(
            "shell",
            "input",
            "swipe",
            str(x),
            str(start_y),
            str(x),
            str(end_y),
            str(SWIPE_DURATION_MS),
            timeout=15,
            retries=1,
        )
    except DeviceUnavailableError as error:
        error_text = str(error)
        if "INJECT_EVENTS permission" not in error_text:
            raise
        log.warning(
            "ADB swipe запрещен системой, переключаюсь на uiautomator2 swipe: %s",
            error_text,
        )
        swipe_via_uiautomator2(
            x,
            start_y,
            end_y,
            duration_ms=SWIPE_DURATION_MS,
        )
    time.sleep(SWIPE_PAUSE_SEC)


def page_xml() -> str:
    try:
        device = ensure_device()
        return device.dump_hierarchy()
    except Exception as error:
        raise DeviceUnavailableError(f"Не удалось получить XML экрана: {error}") from error


def load_xml(xml_file: str | None = None, save_dump: str | None = None) -> str:
    if xml_file:
        xml = Path(xml_file).read_text(encoding="utf-8", errors="replace")
    else:
        xml = page_xml()

    if save_dump:
        Path(save_dump).write_text(xml, encoding="utf-8")

    return xml


def safe_load_live_texts() -> list[str]:
    xml = load_xml()
    return extract_texts(xml)


def unique_cards(cards: list[dict[str, str | int | bool | None]]):
    deduped = {}
    for card in cards:
        deduped[str(card["key"])] = card
    return list(deduped.values())


def sort_cards(cards: list[dict[str, str | int | bool | None]]):
    return sorted(
        cards,
        key=lambda card: (
            normalize_text(str(card["time_text"])),
            normalize_text(str(card["warehouse_name"])),
            normalize_text(str(card["warehouse_text"])),
        ),
    )


def collect_live_scan(screen_count: int | None = None) -> dict[str, object]:
    total_screens = max(1, screen_count or MONITOR_FEED_DEPTH)
    visible_cards_all = []
    hot_cards_all = []
    seen_xml = set()
    hot_section_detected = False
    scanned_screens = 0
    successful_swipes = 0

    with device_io_lock:
        try:
            for page_index in range(total_screens):
                xml = load_xml()
                xml_signature = hashlib.md5(xml.encode("utf-8", errors="ignore")).hexdigest()
                if xml_signature in seen_xml:
                    break
                seen_xml.add(xml_signature)
                scanned_screens += 1

                texts = extract_texts(xml)
                visible_cards = find_shift_cards(texts, hot_only=False)
                visible_cards_all.extend(visible_cards)

                page_has_hot_marker = any(is_hot_section_marker(text) for text in texts)
                if page_has_hot_marker:
                    hot_section_detected = True
                    hot_cards_all.extend(find_shift_cards(texts, hot_only=True))
                elif hot_section_detected:
                    hot_cards_all.extend(visible_cards)

                if page_index + 1 < total_screens:
                    try:
                        refresh_screen()
                        successful_swipes += 1
                    except Exception as error:
                        log.warning(
                            "Не удалось пролистать экран, завершаю текущий проход: %s",
                            error,
                        )
                        break
        finally:
            for _ in range(successful_swipes):
                try:
                    refresh_screen(reverse=True)
                except Exception as error:
                    log.warning("Не удалось вернуть экран в исходную позицию: %s", error)
                    break

    visible_cards_all = sort_cards(unique_cards(visible_cards_all))
    hot_cards_all = sort_cards(unique_cards(hot_cards_all))
    priority_cards = filter_priority_cards(visible_cards_all)

    return {
        "screen_count_requested": total_screens,
        "screen_count_scanned": scanned_screens,
        "visible_cards": visible_cards_all,
        "hot_cards": hot_cards_all,
        "priority_cards": priority_cards,
        "hot_section_detected": hot_section_detected,
    }


def extract_texts(xml: str) -> list[str]:
    try:
        root = ET.fromstring(xml)
        return [node.attrib["text"] for node in root.iter() if node.attrib.get("text")]
    except ET.ParseError:
        # Резервный путь: декодируем XML entities, иначе тексты с
        # кавычками/амперсандами потеряются или превратятся в "&amp;".
        return [html.unescape(item) for item in re.findall(r'text="([^"]*)"', xml)]


def strip_process_suffix(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    parts = re.split(r"\s[•·]\s", normalized, maxsplit=1)
    if len(parts) < 2:
        return normalized.strip()
    return parts[1].strip()


def extract_process_suffix(text: str) -> str | None:
    normalized = unicodedata.normalize("NFKC", text or "")
    parts = re.split(r"\s[•·]\s", normalized, maxsplit=1)
    process_text = parts[0].strip()
    return process_text or None


def extract_shift_time(text: str) -> str | None:
    normalized = unicodedata.normalize("NFKC", text or "")
    match = re.search(r"\b\d{1,2}:\d{2}\b(?:\s*[–—-]\s*\d{1,2}:\d{2}\b)?", normalized)
    return match.group(0) if match else None


def normalize_shift_range(shift_time: str | None) -> str | None:
    if not shift_time:
        return None
    normalized = unicodedata.normalize("NFKC", shift_time)
    match = re.search(
        r"(\d{1,2}:\d{2})\s*[–—-]\s*(\d{1,2}:\d{2})",
        normalized,
    )
    if not match:
        return None

    start_raw, end_raw = match.groups()

    def fmt(value: str) -> str:
        hour_text, minute_text = value.split(":")
        return f"{int(hour_text):02d}:{minute_text}"

    return f"{fmt(start_raw)}-{fmt(end_raw)}"


def extract_warehouse_base(text: str) -> str | None:
    normalized = unicodedata.normalize("NFKC", text or "")
    if "•" not in normalized and "·" not in normalized:
        return None

    base_name = strip_process_suffix(normalized)
    if not re.search(r"[A-Za-zА-Яа-яЁё]", base_name):
        return None

    return base_name


def match_priority_warehouse(text: str) -> dict[str, str | int] | None:
    base_name = extract_warehouse_base(text)
    if not base_name:
        return None

    normalized_name = normalize_text(base_name)
    for warehouse in NORMALIZED_WAREHOUSES:
        if normalized_name == warehouse["name_norm"]:
            return {
                "name": warehouse["name"],
                "priority": warehouse["priority"],
                "base_name": base_name,
            }

    return None


def is_high_priority_warehouse(text: str) -> bool:
    base_name = extract_warehouse_base(text)
    if not base_name:
        return False
    return normalize_text(base_name) in NORMALIZED_HIGH_PRIORITY_WAREHOUSES


def is_hot_section_marker(text: str) -> bool:
    return HOT_SECTION_MARKER.lower() in normalize_text(text)


def is_special_position_card(text: str) -> bool:
    normalized = normalize_text(text)
    return any(keyword in normalized for keyword in NORMALIZED_SPECIAL_POSITION_KEYWORDS)


def match_interesting_process(text: str) -> dict[str, str | int] | None:
    process_text = extract_process_suffix(text)
    if not process_text:
        return None

    normalized_process = normalize_text(process_text)
    for index, (process_name, keyword) in enumerate(
        zip(PROCESS_PRIORITY_KEYWORDS, NORMALIZED_PROCESS_PRIORITY_KEYWORDS),
        start=1,
    ):
        if keyword and keyword in normalized_process:
            return {
                "name": process_name,
                "priority": index,
                "process_text": process_text,
            }

    for keyword in NORMALIZED_INTERESTING_PROCESS_KEYWORDS:
        if keyword and keyword in normalized_process:
            return {
                "name": process_text,
                "priority": 999,
                "process_text": process_text,
            }

    return None


def is_interesting_shift_time(shift_time: str | None) -> bool:
    normalized_range = normalize_shift_range(shift_time)
    if not INTERESTING_SHIFT_RANGES:
        return True
    return normalized_range in INTERESTING_SHIFT_RANGES


def build_shift_card(time_text: str, warehouse_text: str) -> dict[str, str | int | bool | None]:
    priority_match = match_priority_warehouse(warehouse_text)
    process_match = match_interesting_process(warehouse_text)
    warehouse_base = extract_warehouse_base(warehouse_text) or strip_process_suffix(
        warehouse_text
    )
    is_special_position = is_special_position_card(warehouse_text)
    is_high_priority = is_high_priority_warehouse(warehouse_text)
    shift_time = extract_shift_time(time_text)
    shift_range = normalize_shift_range(shift_time)

    return {
        "key": " | ".join(
            [
                normalize_text(time_text),
                normalize_text(warehouse_base),
            ]
        ),
        "time_text": time_text,
        "shift_time": shift_time,
        "shift_range": shift_range,
        "warehouse_text": warehouse_text,
        "warehouse_base": warehouse_base,
        "process_text": process_match["process_text"] if process_match else extract_process_suffix(warehouse_text),
        "warehouse_name": priority_match["name"] if priority_match else warehouse_base,
        "priority": priority_match["priority"] if priority_match else None,
        "is_priority": bool(priority_match),
        "is_special_position": is_special_position,
        "is_high_priority_warehouse": is_high_priority,
        "interesting_process_priority": process_match["priority"] if process_match else None,
        "is_interesting_process": bool(process_match),
        "is_interesting_shift_time": is_interesting_shift_time(shift_time),
    }


def find_shift_cards(
    texts: list[str],
    hot_only: bool = False,
) -> list[dict[str, str | int | bool | None]]:
    cards = {}
    start_index = 0

    if hot_only:
        for index, text in enumerate(texts):
            if is_hot_section_marker(text):
                start_index = index + 1
                break

    for index in range(start_index, len(texts)):
        current_text = texts[index]

        for next_index in range(index + 1, min(index + PAIR_LOOKAHEAD + 1, len(texts))):
            next_text = texts[next_index]

            current_time = extract_shift_time(current_text)
            next_time = extract_shift_time(next_text)
            current_warehouse = extract_warehouse_base(current_text)
            next_warehouse = extract_warehouse_base(next_text)

            if current_time and next_warehouse:
                card = build_shift_card(current_text, next_text)
            elif current_warehouse and next_time:
                card = build_shift_card(next_text, current_text)
            else:
                continue

            cards[card["key"]] = card

    return list(cards.values())


def filter_priority_cards(cards: list[dict[str, str | int | bool | None]]):
    priority_cards = [card for card in cards if card["is_priority"]]
    return sorted(
        priority_cards,
        key=lambda card: (
            int(card["priority"]) if card["priority"] is not None else 999,
            normalize_text(str(card["time_text"])),
            normalize_text(str(card["warehouse_name"])),
        ),
    )


def alert_priority(card: dict[str, str | int | bool | None]) -> int | None:
    if not card.get("is_interesting_shift_time"):
        return None
    if card.get("is_special_position") and card.get("is_high_priority_warehouse"):
        return 3
    if card.get("is_special_position"):
        return 1
    if card.get("is_high_priority_warehouse"):
        return 2
    return None


def alert_sort_rank(card: dict[str, str | int | bool | None]) -> int:
    priority = alert_priority(card)
    if priority == 3:
        return 0
    if priority == 1:
        return 1
    if priority == 2:
        return 2
    return 999


def filter_interesting_cards(cards: list[dict[str, str | int | bool | None]]):
    interesting_cards = [
        card
        for card in cards
        if is_alert_enabled(alert_priority(card))
    ]
    return sorted(
        interesting_cards,
        key=lambda card: (
            alert_sort_rank(card),
            normalize_text(str(card["time_text"])),
            normalize_text(str(card["warehouse_name"])),
        ),
    )


def format_card(card: dict[str, str | int | bool | None], index: int | None = None) -> str:
    prefix = f"{index}. " if index is not None else ""
    match_priority = alert_priority(card)
    priority = f" [сигнал #{match_priority}]" if match_priority is not None else ""
    special_position = " [не профиль]" if card.get("is_special_position") else ""
    high_priority_warehouse = (
        " [ТСЦ Кубань]"
        if card.get("is_high_priority_warehouse")
        else ""
    )
    return (
        f"{prefix}{card['time_text']}\n"
        f"{card['warehouse_text']}{priority}{special_position}{high_priority_warehouse}"
    )


def format_cards_message(
    title: str,
    cards: list[dict[str, str | int | bool | None]],
) -> str:
    if not cards:
        return f"{title}\nНичего не найдено."

    lines = [title]
    for index, card in enumerate(cards, start=1):
        lines.append("")
        lines.append(format_card(card, index))
    return "\n".join(lines)


def print_cards(title: str, cards: list[dict[str, str | int | bool | None]]):
    print(f"{title}: {len(cards)}")
    if not cards:
        print("Ничего не найдено.")
        return

    for index, card in enumerate(cards, start=1):
        print(format_card(card, index))
        print()


def print_scan_summary_from_result(scan_result: dict[str, object]):
    print(
        "Просканировано экранов: "
        f"{scan_result['screen_count_scanned']} из {scan_result['screen_count_requested']}"
    )
    print_cards("Все найденные смены", list(scan_result["visible_cards"]))
    print_cards("Горячие смены", list(scan_result["hot_cards"]))
    print_cards("Приоритетные смены", list(scan_result["priority_cards"]))


def print_scan_summary(texts: list[str]):
    visible_cards = sort_cards(find_shift_cards(texts, hot_only=False))
    hot_cards = sort_cards(find_shift_cards(texts, hot_only=True))
    priority_cards = filter_priority_cards(visible_cards)

    print_cards("Все найденные смены", visible_cards)
    print_cards("Горячие смены", hot_cards)
    print_cards("Приоритетные смены", priority_cards)


def send_hot_cards(cards: list[dict[str, str | int | bool | None]], title: str):
    message = format_cards_message(title, cards)
    send_tg(message)
    print("Отправлено в Telegram.")
    print_cards("Горячие смены", cards)


def current_status_text() -> str:
    lines = [
        "Статус watch_ozon.py",
        f"Интервал проверки: {CHECK_EVERY_SEC} сек",
        f"Таймаут Telegram: connect={TELEGRAM_CONNECT_TIMEOUT_SEC}s, read={TELEGRAM_READ_TIMEOUT_SEC}s",
        f"Дневные смены: {', '.join(INTERESTING_SHIFT_RANGES)}",
        f"Сигнал #1: {', '.join(SPECIAL_POSITION_KEYWORDS)} на любом складе",
        f"Сигнал #2: {', '.join(HIGH_PRIORITY_WAREHOUSES)} с любым процессом",
        f"Сигнал #3: {', '.join(SPECIAL_POSITION_KEYWORDS)} на {', '.join(HIGH_PRIORITY_WAREHOUSES)}",
        active_alerts_text(),
    ]

    try:
        with device_io_lock:
            device = ensure_device()
            serial = os.getenv("ANDROID_SERIAL") or getattr(device, "serial", "default")
            width, height = device.window_size()
            lines.append(f"Android: подключено ({serial}, {width}x{height})")
    except Exception as error:
        lines.append(f"Android: ошибка подключения ({error})")

    return "\n".join(lines)


def current_scan_message(mode: str) -> str:
    scan_result = collect_live_scan()
    if mode == "hot":
        return format_cards_message("Горячие смены", list(scan_result["hot_cards"]))
    if mode == "priority":
        return format_cards_message(
            "Приоритетные смены", list(scan_result["priority_cards"])
        )
    return format_cards_message(
        f"Подходящие сигналы ({active_alerts_text()})",
        filter_interesting_cards(list(scan_result["visible_cards"])),
    )


def current_scan_cards(mode: str) -> list[dict[str, str | int | bool | None]]:
    scan_result = collect_live_scan()
    if mode == "hot":
        return list(scan_result["hot_cards"])
    if mode == "priority":
        return list(scan_result["priority_cards"])
    return filter_interesting_cards(list(scan_result["visible_cards"]))


def read_updates_offset() -> int | None:
    try:
        return int(TELEGRAM_UPDATES_OFFSET_FILE.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return None
    except Exception:
        return None


def write_updates_offset(offset: int):
    TELEGRAM_UPDATES_OFFSET_FILE.write_text(str(offset), encoding="utf-8")


def load_sent_cache():
    try:
        raw = SENT_CACHE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except Exception as error:
        log.warning("Не удалось прочитать sent_cache: %s", error)
        return

    try:
        data = json.loads(raw)
    except ValueError as error:
        log.warning("Sent_cache содержит невалидный JSON: %s", error)
        return

    cutoff = time.time() - SENT_CACHE_TTL_SEC
    if isinstance(data, dict):
        with _sent_cache_lock:
            for key, ts in data.items():
                try:
                    ts_value = float(ts)
                except (TypeError, ValueError):
                    continue
                if ts_value >= cutoff:
                    sent_cache[str(key)] = ts_value


def _save_sent_cache_locked():
    # _sent_cache_lock должен быть взят вызывающей стороной.
    try:
        tmp = SENT_CACHE_FILE.with_suffix(SENT_CACHE_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(sent_cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, SENT_CACHE_FILE)
    except Exception as error:
        log.warning("Не удалось сохранить sent_cache: %s", error)


def prune_sent_cache():
    with _sent_cache_lock:
        if not sent_cache:
            return
        cutoff = time.time() - SENT_CACHE_TTL_SEC
        expired_keys = [key for key, ts in sent_cache.items() if ts < cutoff]
        if not expired_keys:
            return
        for key in expired_keys:
            sent_cache.pop(key, None)
        _save_sent_cache_locked()


def has_sent_card(card_key: str) -> bool:
    with _sent_cache_lock:
        return card_key in sent_cache


def mark_card_sent(card_key: str):
    with _sent_cache_lock:
        sent_cache[card_key] = time.time()
        _save_sent_cache_locked()


def is_emulator_down_reported() -> bool:
    with _emulator_state_lock:
        return emulator_down_reported


def set_emulator_down_reported(value: bool):
    global emulator_down_reported
    with _emulator_state_lock:
        emulator_down_reported = value


def get_tg_updates(offset: int | None = None, timeout: int | None = None):
    poll_timeout = timeout if timeout is not None else TELEGRAM_POLL_TIMEOUT_SEC
    params = {"limit": 20, "timeout": poll_timeout}
    if offset is not None:
        params["offset"] = offset
    return telegram_api(
        "getUpdates",
        params=params,
        timeout_override=(
            TELEGRAM_CONNECT_TIMEOUT_SEC,
            max(TELEGRAM_READ_TIMEOUT_SEC, float(poll_timeout) + 5.0),
        ),
    )


def normalize_bot_command(text: str | None) -> str | None:
    if not text:
        return None
    normalized = normalize_text(text)
    return BOT_COMMANDS.get(normalized)


def send_menu():
    send_tg_quiet(menu_text(), reply_markup=MAIN_MENU_KEYBOARD)


def handle_bot_command(command: str):
    if command == "menu":
        send_menu()
        return
    if command == "help":
        send_tg_quiet(help_text(), reply_markup=MAIN_MENU_KEYBOARD)
        return
    if command == "signals":
        send_tg_quiet(signal_rules_text(), reply_markup=MAIN_MENU_KEYBOARD)
        return
    if command == "alerts_all":
        set_active_alert_priorities({1, 2, 3})
        send_tg_quiet(
            "Включены все сигналы.\n\n" + signal_rules_text(),
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return
    if command == "alerts_1":
        set_active_alert_priorities({1})
        send_tg_quiet(
            "Оставил только сигнал #1.\n\n" + signal_rules_text(),
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return
    if command == "alerts_2":
        set_active_alert_priorities({2})
        send_tg_quiet(
            "Оставил только сигнал #2.\n\n" + signal_rules_text(),
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return
    if command == "alerts_3":
        set_active_alert_priorities({3})
        send_tg_quiet(
            "Оставил только сигнал #3.\n\n" + signal_rules_text(),
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return
    if command == "status":
        send_tg_quiet(current_status_text(), reply_markup=MAIN_MENU_KEYBOARD)
        return
    if command == "test":
        send_tg_quiet(
            "Тест Telegram: связь с ботом работает.",
            reply_markup=MAIN_MENU_KEYBOARD,
        )
        return
    if command in {"scan", "hot", "priority"}:
        # Скан блокирует device_io_lock на несколько секунд (свайпы по экрану).
        # Запускаем в отдельном потоке, чтобы long-poll Telegram-меню
        # продолжал принимать новые команды.
        def run_scan():
            try:
                cards = current_scan_cards(command)
                if not cards:
                    send_tg_safe("Подходящих сигналов сейчас нет.")
                    log.info("Ручная проверка: подходящих сигналов нет")
                    return
                title = (
                    f"Подходящие сигналы ({active_alerts_text()})"
                    if command == "scan"
                    else "Горячие смены"
                    if command == "hot"
                    else "Приоритетные смены"
                )
                send_tg_quiet(
                    format_cards_message(title, cards),
                    reply_markup=MAIN_MENU_KEYBOARD,
                )
            except Exception as scan_error:
                log.exception("Ошибка ручной проверки")
                try:
                    send_tg_quiet(
                        f"Не удалось прочитать экран Android: {scan_error}",
                        reply_markup=MAIN_MENU_KEYBOARD,
                    )
                except Exception:
                    pass

        threading.Thread(
            target=run_scan,
            name=f"watch-ozon-scan-{command}",
            daemon=True,
        ).start()
        return

    send_tg_quiet(
        "Не понял команду. Нажмите кнопку из меню или отправьте /help.",
        reply_markup=MAIN_MENU_KEYBOARD,
    )


def run_telegram_menu_loop():
    log.info("Запущен Telegram-режим управления.")
    log.info("Откройте чат с ботом и нажмите /start или напишите 'Меню'.")
    offset = read_updates_offset()

    if offset is None:
        try:
            bootstrap_payload = get_tg_updates(timeout=0)
            bootstrap_updates = (
                bootstrap_payload.get("result", [])
                if isinstance(bootstrap_payload, dict)
                else []
            )
            if bootstrap_updates:
                last_update_id = bootstrap_updates[-1].get("update_id")
                if isinstance(last_update_id, int):
                    offset = last_update_id + 1
                    write_updates_offset(offset)
        except Exception as error:
            log.warning("Не удалось инициализировать offset Telegram: %s", error)

    try:
        send_menu()
    except Exception as error:
        log.warning("Не удалось отправить меню в Telegram: %s", error)

    while True:
        try:
            updates_payload = get_tg_updates(offset=offset, timeout=TELEGRAM_POLL_TIMEOUT_SEC)
            updates = updates_payload.get("result", []) if isinstance(updates_payload, dict) else []

            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                    write_updates_offset(offset)

                message = update.get("message") or update.get("edited_message") or {}
                chat = message.get("chat") or {}
                if str(chat.get("id")) != str(CHAT_ID):
                    continue

                text = message.get("text")
                command = normalize_bot_command(text)
                if command:
                    log.info("Команда из Telegram: %s", text)
                    handle_bot_command(command)
        except KeyboardInterrupt:
            log.info("Telegram-меню остановлено пользователем")
            break
        except Exception as error:
            log.warning("Ошибка Telegram-меню: %s", error)
            time.sleep(5)


def send_test_message():
    message = "Тестовое сообщение от watch_ozon.py"
    send_tg(message)
    print("Тестовое сообщение отправлено в Telegram.")


def send_custom_message(text: str):
    send_tg(text)
    print("Пользовательское сообщение отправлено в Telegram.")


def run_monitor_loop():
    device = wait_for_device()
    width, height = device.window_size()
    serial = os.getenv("ANDROID_SERIAL") or getattr(device, "serial", "default")

    log.info("Подключено устройство: %s", serial)
    log.info("Размер экрана: %sx%s", width, height)
    log.info("Следим за приоритетными складами:")
    for warehouse in PRIORITY_WAREHOUSES:
        log.info("- %s", warehouse)
    log.info("Дополнительно следим за позициями:")
    for keyword in SPECIAL_POSITION_KEYWORDS:
        log.info("- %s", keyword)
    log.info("Интересуют только дневные смены: %s", ", ".join(INTERESTING_SHIFT_RANGES))
    log.info("Сигнал #1: %s на любом складе", ", ".join(SPECIAL_POSITION_KEYWORDS))
    log.info("Сигнал #2: %s с любым процессом", ", ".join(HIGH_PRIORITY_WAREHOUSES))
    log.info(
        "Сигнал #3: %s на %s",
        ", ".join(SPECIAL_POSITION_KEYWORDS),
        ", ".join(HIGH_PRIORITY_WAREHOUSES),
    )
    log.info("Старт наблюдения")
    if SEND_STARTUP_NOTIFICATION:
        send_tg_safe(
            "Мониторинг Ozon Job запущен.\n"
            f"Устройство: {serial}\n"
            f"Интервал: {CHECK_EVERY_SEC} сек\n"
            f"Дневные смены: {', '.join(INTERESTING_SHIFT_RANGES)}\n"
            f"Сигнал #1: {', '.join(SPECIAL_POSITION_KEYWORDS)}\n"
            f"Сигнал #2: {', '.join(HIGH_PRIORITY_WAREHOUSES)}\n"
            f"Сигнал #3: {', '.join(SPECIAL_POSITION_KEYWORDS)} на {', '.join(HIGH_PRIORITY_WAREHOUSES)}"
        )

    while True:
        try:
            scan_result = collect_live_scan()
        except DeviceUnavailableError as error:
            log.warning("Ошибка устройства: %s", error)
            reset_device_connection()
            if not is_emulator_down_reported():
                if SEND_DEVICE_STATUS_NOTIFICATIONS:
                    send_tg_safe(f"Потеряна связь с эмулятором: {error}")
                set_emulator_down_reported(True)

            try:
                recovered_device = wait_for_device()
                width, height = recovered_device.window_size()
                serial = os.getenv("ANDROID_SERIAL") or getattr(
                    recovered_device, "serial", "default"
                )
                log.info("Переподключено устройство: %s (%sx%s)", serial, width, height)
                time.sleep(min(CHECK_EVERY_SEC, 5))
            except Exception as reconnect_error:
                log.warning("Ошибка переподключения: %s", reconnect_error)
                time.sleep(RECONNECT_RETRY_SEC)
            continue
        except Exception as error:
            log.exception("Ошибка логики мониторинга")
            time.sleep(CHECK_EVERY_SEC)
            continue

        try:
            prune_sent_cache()
            if is_emulator_down_reported():
                current_serial = os.getenv("ANDROID_SERIAL") or getattr(
                    ensure_device(), "serial", "default"
                )
                if SEND_DEVICE_STATUS_NOTIFICATIONS:
                    send_tg_safe(
                        "Связь с эмулятором восстановлена.\n"
                        f"Устройство: {current_serial}"
                    )
                set_emulator_down_reported(False)

            interesting_cards = filter_interesting_cards(list(scan_result["visible_cards"]))

            for card in interesting_cards:
                if has_sent_card(str(card["key"])):
                    continue

                match_priority = alert_priority(card)
                if match_priority == 3:
                    message = (
                        f"Сигнал #3: дневная смена {', '.join(SPECIAL_POSITION_KEYWORDS)} "
                        f"на {', '.join(HIGH_PRIORITY_WAREHOUSES)}\n"
                        f"Склад: {card['warehouse_name']}\n"
                        f"Время: {card['time_text']}\n"
                        f"Карточка: {card['warehouse_text']}"
                    )
                elif match_priority == 1:
                    message = (
                        f"Сигнал #1: дневная смена {', '.join(SPECIAL_POSITION_KEYWORDS)}\n"
                        f"Склад: {card['warehouse_name']}\n"
                        f"Время: {card['time_text']}\n"
                        f"Карточка: {card['warehouse_text']}"
                    )
                elif match_priority == 2:
                    message = (
                        f"Сигнал #2: дневная смена на {', '.join(HIGH_PRIORITY_WAREHOUSES)}\n"
                        f"Склад: {card['warehouse_name']}\n"
                        f"Время: {card['time_text']}\n"
                        f"Карточка: {card['warehouse_text']}"
                    )
                else:
                    continue
                send_tg(message)
                log.info("Отправлено: %s", message.replace("\n", " | "))
                mark_card_sent(str(card["key"]))

            time.sleep(CHECK_EVERY_SEC)
        except KeyboardInterrupt:
            log.info("Остановлено пользователем")
            break
        except Exception as error:
            log.exception("Ошибка в цикле отправки/обработки")
            time.sleep(CHECK_EVERY_SEC)


def _supervised(target, name: str):
    def wrapper():
        try:
            target()
        except BaseException as error:
            log.exception("Поток %s завершился аварийно", name)
            try:
                send_tg_safe(f"Поток {name} упал: {error}")
            except Exception:
                pass
    return wrapper


def run_combined_service():
    monitor_thread = threading.Thread(
        target=_supervised(run_monitor_loop, "watch-ozon-monitor"),
        name="watch-ozon-monitor",
        daemon=True,
    )
    menu_thread = threading.Thread(
        target=_supervised(run_telegram_menu_loop, "watch-ozon-telegram-menu"),
        name="watch-ozon-telegram-menu",
        daemon=True,
    )
    monitor_thread.start()
    menu_thread.start()

    monitor_warned = False
    menu_warned = False
    try:
        while monitor_thread.is_alive() or menu_thread.is_alive():
            if not monitor_thread.is_alive() and not monitor_warned:
                log.warning("Поток мониторинга остановлен")
                monitor_warned = True
            if not menu_thread.is_alive() and not menu_warned:
                log.warning("Поток Telegram-меню остановлен")
                menu_warned = True
            time.sleep(1)
    except KeyboardInterrupt:
        log.info("Остановлено пользователем")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Мониторинг смен Ozon Job и отправка уведомлений в Telegram."
    )
    parser.add_argument(
        "--tg-debug",
        action="store_true",
        help="Проверить Telegram API: getMe, getChat и getUpdates.",
    )
    parser.add_argument(
        "--tg-menu",
        action="store_true",
        help="Запустить Telegram-меню с кнопками для удаленной проверки.",
    )
    parser.add_argument(
        "--send-text",
        help="Отправить произвольный текст в Telegram и выйти.",
    )
    parser.add_argument(
        "--test-telegram",
        action="store_true",
        help="Отправить одно тестовое сообщение в Telegram и выйти.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Один раз просканировать экран и вывести найденные смены.",
    )
    parser.add_argument(
        "--send-hot",
        action="store_true",
        help="Отправить в Telegram все горячие смены, видимые на текущем экране.",
    )
    parser.add_argument(
        "--xml-file",
        help="Взять XML из файла вместо живого экрана эмулятора.",
    )
    parser.add_argument(
        "--save-dump",
        help="Сохранить текущий XML экрана в указанный файл.",
    )
    return parser


def main():
    configure_console()
    load_sent_cache()
    load_alert_state()
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.tg_debug:
            debug_telegram()
            return

        if args.tg_menu:
            run_combined_service()
            return

        if args.send_text:
            send_custom_message(args.send_text)
            return

        if args.test_telegram:
            send_test_message()
            return

        if args.once or args.send_hot or args.xml_file or args.save_dump:
            if args.xml_file:
                xml = load_xml(xml_file=args.xml_file, save_dump=args.save_dump)
                texts = extract_texts(xml)

                if args.once:
                    print_scan_summary(texts)

                if args.send_hot:
                    hot_cards = sort_cards(find_shift_cards(texts, hot_only=True))
                    send_hot_cards(hot_cards, "Горячие смены из XML")
            else:
                if args.save_dump and not (args.once or args.send_hot):
                    load_xml(save_dump=args.save_dump)
                else:
                    scan_result = collect_live_scan()
                    if args.save_dump:
                        load_xml(save_dump=args.save_dump)

                    if args.once:
                        print_scan_summary_from_result(scan_result)

                    if args.send_hot:
                        send_hot_cards(
                            list(scan_result["hot_cards"]),
                            (
                                "Горячие смены"
                                f" (просканировано экранов: {scan_result['screen_count_scanned']})"
                            ),
                        )

            return

        run_combined_service()
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    main()

