import asyncio
import json
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError

SEARCH_API_URL_PATTERN = "h5api.m.goofish.com/h5/mtop.taobao.idlemtopsearch.pc.search"
LOGIN_URL_MARKERS = ("passport.goofish.com", "mini_login")
RISK_CONTROL_SELECTORS = ("div.baxia-dialog-mask", "div.J_MIDDLEWARE_FRAME_WIDGET")
RISK_RET_MARKERS = ("FAIL_SYS_USER_VALIDATE", "RGV587_ERROR")
LOGIN_RET_MARKERS = (
    "FAIL_SYS_SESSION_EXPIRED",
    "FAIL_SYS_TOKEN_EMPTY",
    "FAIL_SYS_ILLEGAL_ACCESS",
)

URL_CHALLENGE = re.compile(r"login|passport|verify|captcha|mini_login", re.I)
BODY_CHALLENGE = re.compile(
    r"滑块|安全验证|请先?登录|扫码登录|请扫码|人机验证|拖动.{0,6}验证|验证您的身份", re.I
)
EMPTY_RESULT = re.compile(
    r"没有找到你想要的宝贝|未找到相关宝贝|暂无相关宝贝|没有找到相关商品|换个关键词试试"
)
SEARCH_UI = re.compile(r"综合[\s\S]{0,60}(?:新降价|新发布|价格|销量)")
CHALLENGE_SELECTOR = (
    'iframe[src*="captcha" i],iframe[src*="verify" i],iframe[src*="login" i],'
    'iframe[src*="passport" i],[class*="baxia-dialog" i],[id*="nc_wrapper" i],'
    '[class*="login-modal" i],[class*="captcha-modal" i],'
    "div.baxia-dialog-mask,div.J_MIDDLEWARE_FRAME_WIDGET"
)

PROMPT = "检测到登录或验证页面，请在 Chrome 窗口中手动完成后，点击网页上的「我已处理，继续」"
HEADLESS_BLOCK_MSG = "无头模式下检测到闲鱼登录失效或风控验证，请在设置中导入最新登录态 JSON"
HEADLESS_LOGIN_MSG = "无头模式下检测到闲鱼登录失效，请在设置中导入最新登录态 JSON"
HEADLESS_RISK_MSG = "无头模式下检测到闲鱼风控验证，已暂时冷却该账号"


class HumanVerificationRequired(RuntimeError):
    """An explicit login or verification prompt requiring user interaction."""

    def __init__(self, message: str, page_url: str):
        super().__init__(message)
        self.page_url = page_url


class LoginRequiredError(RuntimeError):
    """Raised in headless mode when the account session is expired or requires login."""


class RiskControlError(RuntimeError):
    """Raised in headless mode when risk-control / captcha verification is triggered."""

# These headers are managed by Chromium per request type; forcing XHR values
# into extra_http_headers breaks document/script navigation.
_BROWSER_MANAGED_EXTRA_HEADERS = {
    "accept",
    "accept-encoding",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "cookie",
    "host",
    "origin",
    "proxy-authorization",
    "referer",
    "sec-fetch-dest",
    "sec-fetch-mode",
    "sec-fetch-site",
    "sec-fetch-user",
    "upgrade-insecure-requests",
    "user-agent",
}

PLATFORM_COOKIE_DOMAINS: dict[str, tuple[str, ...]] = {
    "xianyu": ("goofish.com", "taobao.com", "mmstat.com", "aliapp.org"),
    "pdd": ("yangkeduo.com", "pinduoduo.com"),
}

AUTH_COOKIE_NAMES: dict[str, set[str]] = {
    "xianyu": {"cookie2", "csg", "sgcookie", "unb"},
    "pdd": {"PDDAccessToken", "pdd_user_id"},
}

ANTI_DETECT_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en-US', 'en'] });
if (!window.chrome) {
  window.chrome = { runtime: {}, loadTimes: function() {}, csi: function() {} };
}
if (window.navigator && window.navigator.permissions && window.navigator.permissions.query) {
  const originalQuery = window.navigator.permissions.query.bind(window.navigator.permissions);
  window.navigator.permissions.query = (parameters) => (
    parameters && parameters.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : originalQuery(parameters)
  );
}
"""

_TRUTHY = {"1", "true", "yes", "y", "on"}
_CHROMIUM_CRASH_DUMPS_DIRNAME = "chromium-crashpad"
_PRICE_NUM = re.compile(r"(\d+(?:\.\d{1,2})?)")


def _env_truthy(*names: str) -> bool:
    for name in names:
        raw = os.getenv(name)
        if raw is not None and raw.strip() != "":
            return raw.strip().lower() in _TRUTHY
    return False


def is_headless() -> bool:
    return _env_truthy("GUNPLA_HEADLESS", "RUN_HEADLESS")


def verification_window_enabled() -> bool:
    return is_headless() and _env_truthy("GUNPLA_VERIFY_WINDOW")


def _linux_chrome_installed() -> bool:
    return any(
        os.path.exists(p)
        for p in (
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/opt/google/chrome/chrome",
        )
    )


def resolve_browser_channel() -> str | None:
    override = (
        os.getenv("GUNPLA_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL") or ""
    ).strip().lower()
    if override == "chromium":
        return None
    if override in ("chrome", "msedge"):
        return override
    if _env_truthy("RUNNING_IN_DOCKER"):
        return None
    if sys.platform.startswith("linux") and not _linux_chrome_installed():
        return None
    return "chrome"


def build_chromium_launch_args() -> list[str]:
    crash_dumps_dir = os.path.join(tempfile.gettempdir(), _CHROMIUM_CRASH_DUMPS_DIRNAME)
    os.makedirs(crash_dumps_dir, exist_ok=True)
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-dev-shm-usage",
        "--no-sandbox",
        "--disable-breakpad",
        "--disable-crash-reporter",
        "--disable-features=Crashpad",
        f"--crash-dumps-dir={crash_dumps_dir}",
    ]
    if sys.platform.startswith("linux"):
        args.append("--disable-setuid-sandbox")
    return args


def is_valid_account(account: Any) -> bool:
    return isinstance(account, int) and not isinstance(account, bool) and account >= 1


def state_file_path(root: Path, platform: str, account: int) -> Path:
    if platform not in PLATFORM_COOKIE_DOMAINS or not is_valid_account(account):
        raise ValueError("平台或账号无效")
    return root / "data" / "login_states" / f"{platform}-{account}.json"


def list_saved_accounts(root: Path, platform: str) -> list[int]:
    if platform not in PLATFORM_COOKIE_DOMAINS:
        raise ValueError("平台无效")
    found: set[int] = {1}
    state_pat = re.compile(rf"^{re.escape(platform)}-([1-9]\d*)\.json$")
    profile_pat = re.compile(rf"^{re.escape(platform)}-([1-9]\d*)$")

    states_dir = root / "data" / "login_states"
    if states_dir.is_dir():
        for entry in states_dir.iterdir():
            if entry.is_file():
                m = state_pat.match(entry.name)
                if m:
                    found.add(int(m.group(1)))

    profiles_dir = root / "data" / "profiles"
    if profiles_dir.is_dir():
        for entry in profiles_dir.iterdir():
            if entry.is_dir():
                m = profile_pat.match(entry.name)
                if m:
                    found.add(int(m.group(1)))

    return sorted(found)


def _domain_matches(domain: str, platform: str) -> bool:
    host = (domain or "").strip().lstrip(".").lower()
    if not host:
        return False
    return any(
        host == base or host.endswith("." + base)
        for base in PLATFORM_COOKIE_DOMAINS[platform]
    )


def normalize_same_site(value: Any) -> str:
    if value is None:
        return "Lax"
    text = str(value).strip()
    if text in ("None", "Lax", "Strict"):
        return text
    mapping = {
        "no_restriction": "None",
        "none": "None",
        "lax": "Lax",
        "strict": "Strict",
        "unspecified": "Lax",
    }
    return mapping.get(text.lower(), "Lax")


def _clean_cookie(raw: dict[str, Any], *, now_ts: float) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    if not name or raw.get("value") is None:
        return None
    value = str(raw["value"])
    domain = str(raw.get("domain") or "").strip()
    url = str(raw.get("url") or "").strip()
    if not domain and not url:
        return None

    same_site = normalize_same_site(raw.get("sameSite"))
    secure = bool(raw.get("secure", False))
    if same_site == "None":
        secure = True

    cookie: dict[str, Any] = {
        "name": name,
        "value": value,
        "httpOnly": bool(raw.get("httpOnly", False)),
        "secure": secure,
        "sameSite": same_site,
    }
    if domain:
        cookie["domain"] = domain
        cookie["path"] = str(raw.get("path") or "/")
    else:
        cookie["url"] = url

    raw_expires = raw.get("expires")
    if raw_expires is None:
        raw_expires = raw.get("expirationDate")
    if raw_expires is not None:
        try:
            expires = float(raw_expires)
        except (TypeError, ValueError):
            expires = -1.0
        if expires > 0:
            if expires <= now_ts:
                return None
            cookie["expires"] = expires
        # Omit expires for session cookies (None / 0 / -1) so Playwright treats them as session cookies.

    return cookie


def normalize_cookies(
    raw_cookies: list[dict[str, Any]], platform: str | None = None
) -> list[dict[str, Any]]:
    now_ts = time.time()
    result: list[dict[str, Any]] = []
    for raw in raw_cookies:
        cookie = _clean_cookie(raw, now_ts=now_ts)
        if cookie is None:
            continue
        if platform is not None:
            target = cookie.get("domain") or cookie.get("url") or ""
            if cookie.get("url") and "://" in target:
                from urllib.parse import urlsplit

                target = urlsplit(target).hostname or ""
            if not _domain_matches(target, platform):
                continue
        result.append(cookie)
    return result


def _is_session_cookie(cookie: dict[str, Any]) -> bool:
    if "expires" not in cookie or cookie["expires"] is None:
        return True
    try:
        return float(cookie["expires"]) <= 0
    except (TypeError, ValueError):
        return True


def _has_auth_cookie(cookies: list[dict[str, Any]], platform: str) -> bool:
    auth_names = AUTH_COOKIE_NAMES.get(platform, set())
    return any(
        c.get("name") in auth_names and str(c.get("value") or "").strip()
        for c in cookies
    )


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_login_state_payload(raw_text: str, platform: str) -> dict[str, Any]:
    if platform not in PLATFORM_COOKIE_DOMAINS:
        raise ValueError("平台无效")
    try:
        data = json.loads(raw_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("登录态 JSON 格式无效") from exc

    if isinstance(data, list):
        raw_cookies = data
        source_dict: dict[str, Any] = {}
    elif isinstance(data, dict):
        raw_cookies = data.get("cookies")
        source_dict = data
    else:
        raise ValueError("登录态 JSON 必须为对象或 Cookie 数组")

    if not isinstance(raw_cookies, list):
        raise ValueError("登录态 JSON 缺少 cookies 数组")

    cookies = normalize_cookies(raw_cookies, platform=platform)
    if not cookies:
        raise ValueError(f"未在 JSON 中找到有效的{platform}平台 Cookie（可能已过期或域名不匹配）")

    snapshot: dict[str, Any] = {
        "platform": platform,
        "updated_at": _now_iso(),
        "cookies": cookies,
    }
    for key in ("env", "headers", "storage", "origins", "page"):
        value = source_dict.get(key)
        if value:
            snapshot[key] = value
    return snapshot


def save_login_state_dict(
    root: Path, platform: str, account: int, snapshot: dict[str, Any]
) -> dict[str, Any]:
    path = state_file_path(root, platform, account)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    content = json.dumps(snapshot, ensure_ascii=False, indent=2)
    tmp_path.write_text(content, encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
    os.chmod(path, 0o600)
    return login_state_summary(root, platform, account)


def load_login_state(root: Path, platform: str, account: int) -> dict[str, Any] | None:
    try:
        path = state_file_path(root, platform, account)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("cookies"), list):
        return None
    return data


def login_state_summary(root: Path, platform: str, account: int) -> dict[str, Any]:
    snapshot = load_login_state(root, platform, account)
    if snapshot is None:
        return {
            "exists": False,
            "cookie_count": 0,
            "session_cookie_count": 0,
            "has_auth": False,
            "updated_at": None,
        }
    cookies = normalize_cookies(snapshot.get("cookies", []), platform=platform)
    return {
        "exists": True,
        "cookie_count": len(cookies),
        "session_cookie_count": sum(1 for c in cookies if _is_session_cookie(c)),
        "has_auth": _has_auth_cookie(cookies, platform),
        "updated_at": snapshot.get("updated_at"),
    }


def _looks_like_mobile(ua: str) -> bool | None:
    if not ua:
        return None
    lowered = ua.lower()
    if "mobile" in lowered or "android" in lowered or "iphone" in lowered:
        return True
    if "windows" in lowered or "macintosh" in lowered:
        return False
    return None


def _build_extra_headers(raw_headers: Any) -> dict[str, str]:
    if not isinstance(raw_headers, dict):
        return {}
    headers: dict[str, str] = {}
    for key, value in raw_headers.items():
        if not key or value is None:
            continue
        if str(key).lower() in _BROWSER_MANAGED_EXTRA_HEADERS:
            continue
        headers[str(key)] = str(value)
    return headers


def build_context_overrides(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {}
    env = snapshot.get("env") or {}
    headers = snapshot.get("headers") or {}
    navigator = env.get("navigator") or {}
    screen = env.get("screen") or {}
    intl = env.get("intl") or {}

    overrides: dict[str, Any] = {}
    ua = (
        headers.get("User-Agent")
        or headers.get("user-agent")
        or navigator.get("userAgent")
    )
    if ua:
        overrides["user_agent"] = str(ua)

    accept_language = headers.get("Accept-Language") or headers.get("accept-language")
    locale = None
    if accept_language:
        locale = str(accept_language).split(",")[0].strip()
    elif navigator.get("language"):
        locale = str(navigator["language"]).strip()
    if locale:
        overrides["locale"] = locale

    tz = intl.get("timeZone")
    if tz:
        overrides["timezone_id"] = str(tz)

    width = screen.get("width")
    height = screen.get("height")
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        w, h = int(width), int(height)
        if w >= 320 and h >= 320:
            overrides["viewport"] = {"width": w, "height": h}

    dpr = screen.get("devicePixelRatio")
    if isinstance(dpr, (int, float)) and 0.5 <= float(dpr) <= 4.0:
        overrides["device_scale_factor"] = float(dpr)

    extra_headers = _build_extra_headers(headers)
    if extra_headers:
        overrides["extra_http_headers"] = extra_headers

    return overrides


async def capture_and_save_context_state(
    context: Any,
    root: Path,
    platform: str,
    account: int,
    *,
    require_auth: bool = True,
) -> bool:
    if context is None or not callable(getattr(context, "cookies", None)):
        return False
    try:
        raw_cookies = await context.cookies()
    except Exception:
        return False

    cookies = normalize_cookies(raw_cookies, platform=platform)
    if not cookies:
        return False
    if require_auth and not _has_auth_cookie(cookies, platform):
        return False

    previous = load_login_state(root, platform, account) or {}
    snapshot: dict[str, Any] = {
        "platform": platform,
        "updated_at": _now_iso(),
        "cookies": cookies,
    }
    for key in ("env", "headers", "storage", "origins", "page"):
        if previous.get(key):
            snapshot[key] = previous[key]

    save_login_state_dict(root, platform, account, snapshot)
    return True


def _storage_init_script(storage: dict[str, Any]) -> str | None:
    local_data = storage.get("local")
    session_data = storage.get("session")
    payload: dict[str, dict[str, str]] = {}
    if isinstance(local_data, dict) and local_data:
        payload["local"] = {str(k): str(v) for k, v in local_data.items() if v is not None}
    if isinstance(session_data, dict) and session_data:
        payload["session"] = {str(k): str(v) for k, v in session_data.items() if v is not None}
    if not payload:
        return None
    serialized = json.dumps(payload, ensure_ascii=False)
    return (
        "(() => {\n"
        "  if (!location.hostname.endsWith('goofish.com')) return;\n"
        f"  const data = {serialized};\n"
        "  const apply = (store, entries) => {\n"
        "    if (!store || !entries) return;\n"
        "    for (const [k, v] of Object.entries(entries)) {\n"
        "      try { if (store.getItem(k) === null) store.setItem(k, v); } catch (e) {}\n"
        "    }\n"
        "  };\n"
        "  apply(window.localStorage, data.local);\n"
        "  apply(window.sessionStorage, data.session);\n"
        "})();"
    )


async def restore_context_state(
    context: Any, root: Path, platform: str, account: int
) -> bool:
    snapshot = load_login_state(root, platform, account)
    if snapshot is None:
        return False
    cookies = normalize_cookies(snapshot.get("cookies", []), platform=platform)
    restored = False
    if cookies and callable(getattr(context, "add_cookies", None)):
        try:
            await context.add_cookies(cookies)
            restored = True
        except Exception:
            # Retry cookie-by-cookie so a single rejected cookie never blocks session restore.
            for cookie in cookies:
                try:
                    await context.add_cookies([cookie])
                    restored = True
                except Exception:
                    continue
    if platform == "xianyu" and callable(getattr(context, "add_init_script", None)):
        storage = snapshot.get("storage")
        if isinstance(storage, dict):
            script = _storage_init_script(storage)
            if script:
                try:
                    await context.add_init_script(script)
                except Exception:
                    pass
    return restored


def is_search_results_response(response: Any) -> bool:
    url = getattr(response, "url", "") or ""
    status = getattr(response, "status", 0)
    return SEARCH_API_URL_PATTERN in url and status == 200


def check_mtop_response_status(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return "ok"
    ret = payload.get("ret") or []
    ret_text = " ".join(str(x) for x in ret) if isinstance(ret, list) else str(ret)
    if any(marker in ret_text for marker in RISK_RET_MARKERS):
        return "risk"
    if any(marker in ret_text for marker in LOGIN_RET_MARKERS):
        return "login"
    return "ok"


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value))).strip()


def _parse_mtop_price(raw_price: Any) -> float | None:
    if raw_price is None:
        return None
    if isinstance(raw_price, (int, float)):
        val = float(raw_price)
        return round(val, 2) if val > 0 else None
    if isinstance(raw_price, list):
        text = "".join(
            str(p.get("text", "")) for p in raw_price if isinstance(p, dict)
        )
    else:
        text = str(raw_price)
    text = (
        unicodedata.normalize("NFKC", text)
        .replace("当前价", "")
        .replace("¥", "")
        .replace("￥", "")
        .replace(",", "")
        .strip()
    )
    if not text:
        return None
    match = _PRICE_NUM.search(text)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    if "万" in text:
        value *= 10000
    if value <= 0:
        return None
    return round(value, 2)


def _collect_tag_texts(node: Any, out: list[str]) -> None:
    if isinstance(node, str):
        text = _clean_text(node)
        if text:
            out.append(text)
    elif isinstance(node, list):
        for item in node:
            _collect_tag_texts(item, out)
    elif isinstance(node, dict):
        data = node.get("data")
        if isinstance(data, dict) and data.get("content"):
            text = _clean_text(data["content"])
            if text:
                out.append(text)
        for key in ("content", "text", "label", "name", "tagList", "value"):
            if key in node:
                _collect_tag_texts(node[key], out)
        # Walk bucket keys like r1, r2, r3, r4 inside fishTags.
        for key, value in node.items():
            if key not in ("data", "content", "text", "label", "name", "tagList", "value"):
                if isinstance(value, (dict, list)):
                    _collect_tag_texts(value, out)


def _extract_condition_tag(ex_content: dict[str, Any]) -> str:
    labels: list[str] = []
    fish_tags = ex_content.get("fishTags")
    if isinstance(fish_tags, dict):
        _collect_tag_texts(fish_tags, labels)
    cpv_labels = ex_content.get("cpvLabels")
    if cpv_labels:
        _collect_tag_texts(cpv_labels, labels)
    detail_params = ex_content.get("detailParams")
    if isinstance(detail_params, dict) and detail_params.get("cpvLabels"):
        _collect_tag_texts(detail_params["cpvLabels"], labels)

    seen: set[str] = set()
    unique: list[str] = []
    for label in labels:
        if label not in seen:
            seen.add(label)
            unique.append(label)
    return " ".join(unique)


def parse_search_results_json(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    items = data.get("resultList") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        main = (
            entry.get("data", {})
            .get("item", {})
            .get("main", {})
        )
        if not isinstance(main, dict):
            continue
        ex = main.get("exContent")
        if not isinstance(ex, dict):
            continue

        title = _clean_text(ex.get("title"))
        price_cny = _parse_mtop_price(ex.get("price"))
        if not title or price_cny is None:
            continue

        item_id = _clean_text(ex.get("itemId"))
        raw_link = str(main.get("targetUrl") or "").strip()
        if item_id.isdigit():
            item_url = f"https://www.goofish.com/item?id={item_id}"
        else:
            item_url = raw_link.replace("fleamarket://", "https://www.goofish.com/")

        dedupe_key = item_id or item_url
        if dedupe_key:
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

        rows.append(
            {
                "title": title,
                "price_cny": price_cny,
                "seller_name": _clean_text(ex.get("userNickName")),
                "item_url": item_url,
                "condition_tag": _extract_condition_tag(ex),
            }
        )
    return rows


def is_login_url(url: str) -> bool:
    if not url:
        return False
    lowered = unquote(url).lower()
    return any(marker in lowered for marker in LOGIN_URL_MARKERS) or bool(
        URL_CHALLENGE.search(lowered)
    )


async def _wait_events(
    resume_event: asyncio.Event, cancel_event: asyncio.Event, *extra: asyncio.Event
) -> None:
    tasks = [asyncio.create_task(e.wait()) for e in (resume_event, cancel_event, *extra)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if cancel_event.is_set():
            raise asyncio.CancelledError
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def warmup_goofish(page: Page) -> None:
    if getattr(page, "_goofish_warmed", False):
        return
    try:
        await page.goto("https://www.goofish.com/", wait_until="domcontentloaded", timeout=25000)
        await asyncio.sleep(random.uniform(1.0, 2.0))
        if callable(getattr(page, "evaluate", None)):
            await page.evaluate(f"window.scrollBy(0, {random.randint(200, 500)})")
        await asyncio.sleep(random.uniform(0.5, 1.2))
    except PlaywrightTimeoutError:
        pass
    except Exception:
        pass
    page._goofish_warmed = True


async def _has_visible_challenge(page: Page) -> bool:
    locator = page.locator(CHALLENGE_SELECTOR).filter(visible=True)
    if await locator.count() == 0:
        return False
    first = locator.first
    box = await first.bounding_box()
    return not box or (box["width"] >= 100 and box["height"] >= 80)


async def collect_xianyu(
    page: Page,
    url: str,
    on_waiting_human: Callable[[str], None],
    resume_event: asyncio.Event,
    cancel_event: asyncio.Event,
    *,
    root: Path,
    account: int = 1,
    fallback_cards_js: str,
    headless: bool | None = None,
) -> list[dict[str, Any]]:
    if cancel_event.is_set():
        raise asyncio.CancelledError
    if headless is None:
        headless = is_headless()

    closed = getattr(page, "_tracker_closed", None)
    if not isinstance(closed, asyncio.Event):
        closed = asyncio.Event()
        page._tracker_closed = closed
        if callable(getattr(page, "on", None)):
            page.on("close", lambda *_: closed.set())
        ctx = getattr(page, "context", None)
        if callable(getattr(ctx, "on", None)):
            ctx.on("close", lambda *_: closed.set())

    captured: list[dict[str, Any]] = []
    captured_event = asyncio.Event()
    response_tasks: set[asyncio.Task[Any]] = set()

    async def _read_response(response: Any) -> None:
        try:
            payload = await response.json()
        except Exception:
            return
        if isinstance(payload, dict):
            captured.append(payload)
            captured_event.set()

    def _on_response(response: Any) -> None:
        if not is_search_results_response(response):
            return
        task = asyncio.create_task(_read_response(response))
        response_tasks.add(task)
        task.add_done_callback(response_tasks.discard)

    page.on("response", _on_response)
    try:
        await warmup_goofish(page)
        captured.clear()
        captured_event.clear()

        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except PlaywrightTimeoutError:
            pass

        for attempt in range(16):
            if cancel_event.is_set() or closed.is_set():
                raise asyncio.CancelledError
            if not captured_event.is_set():
                try:
                    await asyncio.wait_for(captured_event.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(0.25)

            while True:
                if cancel_event.is_set() or closed.is_set():
                    raise asyncio.CancelledError

                mtop_status = "ok"
                if captured:
                    latest_payload = captured[-1]
                    mtop_status = check_mtop_response_status(latest_payload)

                body = ""
                try:
                    body = await page.locator("body").inner_text()
                except Exception:
                    body = ""

                url_blocked = is_login_url(page.url)
                empty_page = bool(EMPTY_RESULT.search(body))
                search_ready = empty_page or bool(SEARCH_UI.search(body))
                body_blocked = (
                    not search_ready
                    and len(body.strip()) < 600
                    and bool(BODY_CHALLENGE.search(body))
                )
                modal_blocked = False
                if not (url_blocked or body_blocked or mtop_status != "ok"):
                    try:
                        modal_blocked = await _has_visible_challenge(page)
                    except Exception:
                        modal_blocked = False

                if mtop_status == "ok" and not (url_blocked or modal_blocked or body_blocked):
                    break

                if headless:
                    if verification_window_enabled() and (
                        mtop_status == "login" or url_blocked or modal_blocked or body_blocked
                    ):
                        raise HumanVerificationRequired(PROMPT, page.url)
                    if mtop_status == "risk" or modal_blocked:
                        raise RiskControlError(HEADLESS_RISK_MSG)
                    if mtop_status == "login" or url_blocked or body_blocked:
                        raise LoginRequiredError(HEADLESS_LOGIN_MSG)
                    raise RiskControlError(HEADLESS_BLOCK_MSG)

                resume_event.clear()
                on_waiting_human(PROMPT)
                try:
                    if callable(getattr(page, "bring_to_front", None)):
                        await page.bring_to_front()
                except Exception:
                    pass
                await _wait_events(resume_event, cancel_event, closed)
                if closed.is_set():
                    raise asyncio.CancelledError

                captured.clear()
                captured_event.clear()
                # If the user closed the modal or finished login on another page, re-navigate to the target search.
                if is_login_url(page.url) or "goofish.com/search" not in (page.url or ""):
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    except PlaywrightTimeoutError:
                        pass
                else:
                    try:
                        await page.reload(wait_until="domcontentloaded", timeout=30000)
                    except PlaywrightTimeoutError:
                        pass

            if captured:
                payload = captured[-1]
                rows = parse_search_results_json(payload)
                if rows:
                    await capture_and_save_context_state(
                        page.context, root, "xianyu", account, require_auth=True
                    )
                    return rows
                data = payload.get("data")
                result_list = data.get("resultList") if isinstance(data, dict) else None
                if isinstance(result_list, list) and len(result_list) == 0:
                    await capture_and_save_context_state(
                        page.context, root, "xianyu", account, require_auth=True
                    )
                    return []

            if EMPTY_RESULT.search(body):
                await capture_and_save_context_state(
                    page.context, root, "xianyu", account, require_auth=True
                )
                return []

            # Fall back to DOM card scraping only after waiting long enough for MTOP (~4-5s).
            if attempt >= 8:
                rows = await page.evaluate(fallback_cards_js)
                if rows:
                    await capture_and_save_context_state(
                        page.context, root, "xianyu", account, require_auth=True
                    )
                    return rows
            elif attempt == 3:
                try:
                    await page.evaluate("window.scrollBy(0, 550)")
                except Exception:
                    pass
        return []
    finally:
        if callable(getattr(page, "remove_listener", None)):
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass
        for task in list(response_tasks):
            task.cancel()
        if response_tasks:
            await asyncio.gather(*response_tasks, return_exceptions=True)
