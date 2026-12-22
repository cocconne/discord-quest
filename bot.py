#!/usr/bin/env python3
"""
Quest Auto-Completer (COC)
Tất cả emoji lấy từ file emojis.py (riêng modal title dùng text thuần)
"""

import os
import re
import io
import json
import asyncio
import hashlib
import random
import time
import base64
import functools
import logging
import datetime as dt
from typing import Optional, Dict, List, Set, Any
from urllib.parse import parse_qs, urlencode, urlparse

import discord
from discord import app_commands
from discord.ui import Modal, TextInput, Button
from discord.ext import commands
from dotenv import load_dotenv

import requests
import aiohttp
import websockets
import qrcode
from curl_cffi.requests import AsyncSession as CurlSession
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding as asym_padding

from emojis import EMOJIS

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

load_dotenv()

BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "")
NONECAP_API_KEY = os.getenv("NONECAP_API_KEY", "").strip()
NONECAP_API_BASE = "https://api.nonecap.com/v1"

CONFIG_FILE = "config.json"
HISTORY_FILE = "quest_history.json"

# ── Global state ─────────────────────────────────────────────────────────────
active_sessions: Dict[int, 'QuestSession'] = {}
_pending_tokens: Dict[int, str] = {}
build_number: int = 670026

guild_config: Dict[str, dict] = {}
quest_history: Dict[str, list] = {}

# ── Persistence ──────────────────────────────────────────────────────────────
def load_all():
    global guild_config, quest_history
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        for k, v in raw.items():
            if isinstance(v, int):
                raw[k] = {"quest_channel": v}
        guild_config = raw
    except Exception:
        guild_config = {}

    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            quest_history = json.load(f)
    except Exception:
        quest_history = {}

def save_config():
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(guild_config, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def save_history():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(quest_history, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

# ── UI helpers ──────────────────────────────────────────────────────────────
def _layout(*items: discord.ui.Item, timeout: Optional[float] = None) -> discord.ui.LayoutView:
    v = discord.ui.LayoutView(timeout=timeout)
    for item in items:
        v.add_item(item)
    return v

def _text(content: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(content)

def _sep() -> discord.ui.Separator:
    try:
        return discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
    except AttributeError:
        return discord.ui.Separator(visible=True)

def _simple_panel(title: str, desc: str, color: Optional[discord.Color] = None) -> discord.ui.LayoutView:
    container = discord.ui.Container(
        _text(f"## {title}\n{desc}"),
        accent_color=color,
    )
    return _layout(container)

# ─────────────────────────────────────────────────────────────────────────────
#  QUEST AUTO-COMPLETER (COC)
# ─────────────────────────────────────────────────────────────────────────────

API_BASE = "https://discord.com/api/v9"
HEARTBEAT_INTERVAL = 28
DEBUG = False

DEFAULT_PROFILE = {
    "locale": "en-US",
    "timezone": "America/New_York",
    "accept_language": "en-US,en;q=0.9",
}

SUPPORTED_TASKS = [
    "WATCH_VIDEO",
    "PLAY_ON_DESKTOP",
    "PLAY_ON_DESKTOP_V2",
    "STREAM_ON_DESKTOP",
    "PLAY_ACTIVITY",
    "WATCH_VIDEO_ON_MOBILE",
    "PLAY_ON_XBOX",
    "PLAY_ON_PLAYSTATION",
    "ACHIEVEMENT_IN_ACTIVITY",
]
KNOWN_TASK_TYPES = [*SUPPORTED_TASKS, "ACHIEVEMENT_IN_GAME"]

def format_duration(seconds: int) -> str:
    if not seconds: return "?"
    if seconds >= 60: return f"{seconds // 60}m"
    return f"{seconds}s"

def fetch_latest_build_number() -> int:
    FALLBACK = 670026
    try:
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        r = requests.get("https://discord.com/app", headers={"User-Agent": ua}, timeout=15)
        if r.status_code != 200: return FALLBACK
        scripts = re.findall(r'/assets/([a-f0-9]+)\.js', r.text)
        if not scripts: return FALLBACK
        for asset_hash in scripts[-5:]:
            try:
                ar = requests.get(f"https://discord.com/assets/{asset_hash}.js", headers={"User-Agent": ua}, timeout=15)
                m = re.search(r'buildNumber["\s:]+["\s]*(\d{5,7})', ar.text)
                if m: return int(m.group(1))
            except Exception: continue
        return FALLBACK
    except Exception: return FALLBACK

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "discord/1.0.9175 Chrome/128.0.6613.186 "
    "Electron/32.2.7 Safari/537.36"
)

def make_super_properties(build_number: int, locale: str = "en-US") -> str:
    obj = {
        "os": "Windows",
        "browser": "Discord Client",
        "release_channel": "stable",
        "client_version": "1.0.9175",
        "os_version": "10.0.26100",
        "os_arch": "x64",
        "app_arch": "x64",
        "system_locale": locale,
        "browser_user_agent": DESKTOP_UA,
        "browser_version": "32.2.7",
        "client_build_number": build_number,
        "native_build_number": 59498,
        "client_event_source": None,
    }
    return base64.b64encode(json.dumps(obj).encode()).decode()

class DiscordAPI:
    def __init__(self, token: str, build_number: int, country_profile: Optional[dict] = None, proxy_url: Optional[str] = None):
        self.token = token
        self.proxy_url = (proxy_url or os.getenv("DISCORD_PROXY", "")).strip() or None
        try:
            from curl_cffi.requests import Session as CurlSession
            self.session = CurlSession(impersonate="chrome131")
            self._curl_ok = True
        except Exception:
            self.session = requests.Session()
            self._curl_ok = False

        if self.proxy_url:
            try:
                self.session.proxies = {"http": self.proxy_url, "https": self.proxy_url}
            except Exception:
                pass

        locale = DEFAULT_PROFILE.get("locale", "en-US")
        timezone_str = os.getenv("DISCORD_TIMEZONE", "Asia/Ho_Chi_Minh").strip() or DEFAULT_PROFILE.get("timezone", "America/New_York")
        accept_lang = DEFAULT_PROFILE.get("accept_language", "en-US,en;q=0.9")

        sp = make_super_properties(build_number, locale=locale)
        self.session.headers.update({
            "Authorization": token,
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Accept-Language": accept_lang,
            "User-Agent": DESKTOP_UA,
            "X-Super-Properties": sp,
            "X-Discord-Locale": locale,
            "X-Discord-Timezone": timezone_str,
            "Origin": "https://discord.com",
            "Referer": "https://discord.com/channels/@me",
        })
        self._fingerprint_loaded = False
        self._cookies_loaded = False

    def bootstrap_cookies(self, force: bool = False) -> bool:
        if self._cookies_loaded and not force:
            return True
        try:
            r = self.session.get(
                "https://discord.com/app",
                headers={"Accept": "text/html,application/xhtml+xml", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
                timeout=15,
            )
            if r.status_code == 200:
                self._cookies_loaded = True
                return True
        except Exception:
            pass
        return False

    def get(self, path: str, **kwargs):
        kwargs.setdefault("timeout", 30)
        return self.session.get(f"{API_BASE}{path}", **kwargs)

    def post(self, path: str, payload: Optional[dict] = None, **kwargs):
        kwargs.setdefault("timeout", 30)
        return self.session.post(f"{API_BASE}{path}", json=payload, **kwargs)

    def delete(self, path: str, **kwargs):
        kwargs.setdefault("timeout", 30)
        return self.session.delete(f"{API_BASE}{path}", **kwargs)

    def close(self):
        try:
            self.session.headers.pop("Authorization", None)
        except Exception:
            pass
        try:
            self.session.close()
        except Exception:
            pass
        self.token = ""

    def ensure_fingerprint(self, force: bool = False) -> Optional[str]:
        if self._fingerprint_loaded and not force:
            return self.session.headers.get("X-Fingerprint")
        try:
            r = self.get("/experiments")
            if r.status_code == 200:
                fp = r.json().get("fingerprint")
                if fp:
                    self.session.headers["X-Fingerprint"] = fp
                    self._fingerprint_loaded = True
                    return fp
        except Exception:
            pass
        return None

    def get_fingerprint(self) -> Optional[str]:
        return self.ensure_fingerprint(force=True)

    def validate_token(self) -> tuple[bool, Optional[dict]]:
        try:
            r = self.get("/users/@me")
            if r.status_code == 200:
                return True, r.json()
            return False, None
        except Exception:
            return False, None

# ── Quest Info / Result ──────────────────────────────────────────────────────
def _get(d: Optional[dict], *keys):
    if d is None: return None
    for k in keys:
        if k in d: return d[k]
    return None

def get_task_config(quest: dict) -> Optional[dict]:
    cfg = quest.get("config", {})
    return _get(cfg, "taskConfig", "task_config", "taskConfigV2", "task_config_v2")

def get_quest_name(quest: dict) -> str:
    cfg = quest.get("config", {})
    msgs = cfg.get("messages", {})
    name = _get(msgs, "questName", "quest_name")
    if name: return name.strip()
    game = _get(msgs, "gameTitle", "game_title")
    if game: return game.strip()
    app_name = cfg.get("application", {}).get("name")
    if app_name: return app_name
    return f"Quest#{quest.get('id', '?')}"

def get_expires_at(quest: dict) -> Optional[str]:
    cfg = quest.get("config", {})
    return _get(cfg, "expiresAt", "expires_at")

def get_user_status(quest: dict) -> dict:
    us = _get(quest, "userStatus", "user_status")
    return us if isinstance(us, dict) else {}

def _apply_user_status(quest: dict, status_obj: Any) -> bool:
    if not isinstance(status_obj, dict):
        return is_enrolled(quest)
    nested = _get(status_obj, "userStatus", "user_status")
    us = nested if isinstance(nested, dict) else status_obj
    if isinstance(us, dict) and us:
        quest.pop("userStatus", None)
        quest["user_status"] = us
    return is_enrolled(quest)

def is_completable(quest: dict) -> bool:
    expires = get_expires_at(quest)
    if expires:
        try:
            exp_dt = dt.datetime.fromisoformat(expires.replace("Z", "+00:00"))
            if exp_dt <= dt.datetime.now(dt.timezone.utc):
                return False
        except Exception: pass
    tc = get_task_config(quest)
    if not tc or "tasks" not in tc: return False
    tasks = tc["tasks"]
    return any(tasks.get(t) is not None for t in SUPPORTED_TASKS)

def is_enrolled(quest: dict) -> bool:
    us = get_user_status(quest)
    return bool(_get(us, "enrolledAt", "enrolled_at"))

def is_completed(quest: dict) -> bool:
    us = get_user_status(quest)
    if _get(us, "completedAt", "completed_at"):
        return True
    tc = get_task_config(quest)
    task_type = get_task_type(quest)
    if tc and task_type:
        target = tc.get("tasks", {}).get(task_type, {}).get("target", 0)
        done = (us.get("progress", {}) or {}).get(task_type, {}).get("value", 0)
        if target > 0 and done >= target:
            return True
    return False

def is_reward_claimed(quest: dict) -> bool:
    us = get_user_status(quest)
    return bool(_get(us, "rewardCode", "reward_code") or _get(us, "claimedAt", "claimed_at") or _get(us, "rewardClaimed", "reward_claimed"))

def get_task_type(quest: dict) -> Optional[str]:
    tc = get_task_config(quest)
    if not tc or "tasks" not in tc: return None
    for t in KNOWN_TASK_TYPES:
        if tc["tasks"].get(t) is not None:
            return t
    return None

def get_seconds_needed(quest: dict) -> int:
    tc = get_task_config(quest)
    task_type = get_task_type(quest)
    if not tc or not task_type: return 0
    return tc["tasks"][task_type].get("target", 0)

def get_seconds_done(quest: dict) -> float:
    task_type = get_task_type(quest)
    if not task_type: return 0
    us = get_user_status(quest)
    progress = us.get("progress", {}) or {}
    return progress.get(task_type, {}).get("value", 0)

def get_enrolled_at(quest: dict) -> Optional[str]:
    us = get_user_status(quest)
    return _get(us, "enrolledAt", "enrolled_at")

class QuestInfo:
    def __init__(self, quest: dict, countries: Optional[set] = None):
        self._raw = quest
        self.id = quest.get("id")
        self.name = get_quest_name(quest)
        self.task_type = get_task_type(quest) or "?"
        self.seconds_needed = get_seconds_needed(quest)
        self.duration_str = format_duration(self.seconds_needed)
        self.completed = is_completed(quest)
        self.enrolled = is_enrolled(quest)
        self.completable = is_completable(quest)
        self.reward_claimed = is_reward_claimed(quest)
        self.countries: set = countries if countries is not None else set()

    @property
    def country_flags(self) -> str:
        return ""

    @property
    def is_expired(self) -> bool:
        return not self.completable and not self.completed

    @property
    def needs_action(self) -> bool:
        return self.completable and not self.completed

    @property
    def status_emoji(self) -> str:
        if self.completed: return EMOJIS["greentick"]
        if self.is_expired: return EMOJIS["errorX"]
        if self.enrolled: return EMOJIS["kinhngh"]
        return EMOJIS["star"]

    @property
    def status_text(self) -> str:
        if self.completed: return "Hoàn thành"
        if self.is_expired: return "Hết hạn"
        if self.enrolled: return "Đã nhận"
        return "Chưa nhận"

class QuestResult:
    def __init__(self, info: QuestInfo, outcome: str, error: str = ""):
        self.info = info
        self.outcome = outcome
        self.error = error

class QuestSession:
    QUEST_BATCH_SIZE = 7
    QUEST_BATCH_COOLDOWN_SECONDS = 7 * 60

    def __init__(self, user_id: int, token: str, build_number: int):
        self.user_id = user_id
        self._token = token
        self._build_number = build_number
        self.api = DiscordAPI(token, build_number)
        self.running = False
        self.task: Optional[asyncio.Task] = None
        self.start_time = dt.datetime.now()
        self.username: Optional[str] = None
        self.all_infos: list = []
        self.results: list = []
        self.dm_messages: list = []
        self.discord_user = None
        self.guild_id: Optional[int] = None

    FORCE_ENROLL_IDS: list = []

    def _try_force_enroll_quest(self, quest_id: str) -> Optional[dict]:
        try:
            rg = self.api.get(f"/quests/{quest_id}")
            if rg.status_code != 200: return None
            quest_data = rg.json()
            re_ = self.api.post(f"/quests/{quest_id}/enroll", {
                "location": 1, "is_targeted": False,
                "metadata_raw": None, "metadata_sealed": None,
                "traffic_metadata_raw": quest_data.get("traffic_metadata_raw"),
                "traffic_metadata_sealed": quest_data.get("traffic_metadata_sealed"),
            })
            if re_.status_code in (200, 201, 204):
                rg2 = self.api.get(f"/quests/{quest_id}")
                if rg2.status_code == 200: return rg2.json()
                return quest_data
            return None
        except Exception: return None

    def _fetch_quests_sync(self) -> list:
        try:
            r = self.api.get("/quests/@me")
            if r.status_code == 200:
                data = r.json()
                quests = data.get("quests", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                ids = {str(q.get("id")) for q in quests}
                for force_id in self.FORCE_ENROLL_IDS:
                    if force_id not in ids:
                        injected = self._try_force_enroll_quest(force_id)
                        if injected:
                            quests.append(injected)
                        time.sleep(1)
                        r2 = self.api.get("/quests/@me")
                        if r2.status_code == 200:
                            data2 = r2.json()
                            quests2 = data2.get("quests", []) if isinstance(data2, dict) else (data2 if isinstance(data2, list) else [])
                            if quests2: quests = quests2
                return quests
            elif r.status_code == 429:
                retry_after = r.json().get("retry_after", 10)
                time.sleep(retry_after)
                return self._fetch_quests_sync()
            return []
        except Exception: return []

    def _scan_all_countries_sync(self) -> tuple[list, dict]:
        main_quests = self._fetch_quests_sync()
        logger.info(f"[SCAN] Lấy được {len(main_quests)} quests từ session người dùng.")
        for q in main_quests:
            name = get_quest_name(q)
            qid = q.get("id", "?")
            enrolled = bool(_get(get_user_status(q), "enrolledAt", "enrolled_at"))
            completed = bool(_get(get_user_status(q), "completedAt", "completed_at"))
            completable = is_completable(q)
            task_type = get_task_type(q) or "NONE"
            expires = get_expires_at(q) or "?"
            logger.debug(f"[QUEST_LIST] {name!r} | task={task_type} | enrolled={enrolled} completed={completed} completable={completable} | expires={expires[:10] if expires != '?' else '?'}")
        return main_quests, {}

    def _enroll_quest_sync(self, quest: dict) -> bool:
        ok, _ = self._enroll_quest_with_status_sync(quest)
        return ok

    def _refresh_single_quest_sync(self, quest: dict) -> dict:
        qid = quest.get("id")
        if not qid:
            return quest
        try:
            rg = self.api.get(f"/quests/{qid}")
            if rg.status_code == 200:
                body = rg.json()
                if isinstance(body, dict):
                    _apply_user_status(quest, body)
                    for k in ("traffic_metadata_raw", "traffic_metadata_sealed", "trafficMetadataRaw", "trafficMetadataSealed"):
                        if k in body and body[k] is not None:
                            quest[k] = body[k]
                    return body
        except Exception:
            pass
        return quest

    def _enroll_quest_with_status_sync(self, quest: dict) -> tuple[bool, int]:
        qid = quest["id"]
        self.api.ensure_fingerprint()

        raw_meta = _get(quest, "traffic_metadata_raw", "trafficMetadataRaw")
        sealed_meta = _get(quest, "traffic_metadata_sealed", "trafficMetadataSealed")
        if raw_meta is None and sealed_meta is None:
            fresh = self._refresh_single_quest_sync(quest)
            if is_enrolled(quest) or is_completed(quest):
                return True, 200
            raw_meta = _get(fresh, "traffic_metadata_raw", "trafficMetadataRaw")
            sealed_meta = _get(fresh, "traffic_metadata_sealed", "trafficMetadataSealed")

        locations = [11, 1]
        last_status = 0
        for attempt in range(1, 4):
            loc = locations[min(attempt - 1, len(locations) - 1)]
            payload = {
                "location": loc,
                "is_targeted": False,
                "metadata_raw": None,
                "metadata_sealed": None,
                "traffic_metadata_raw": raw_meta,
                "traffic_metadata_sealed": sealed_meta,
            }
            try:
                r = self.api.post(f"/quests/{qid}/enroll", payload, headers={"Referer": "https://discord.com/quest-home"})
                last_status = r.status_code
                if r.status_code == 429:
                    try:
                        retry_after = float(r.json().get("retry_after", 5))
                    except Exception:
                        retry_after = 5.0
                    wait_s = min(retry_after + 1.0, 60.0)
                    logger.warning(f"[ENROLL] Rate limit 429 khi enroll quest {qid}, chờ {wait_s:.1f}s...")
                    time.sleep(wait_s)
                    continue
                if r.status_code in (200, 201, 204):
                    try:
                        body = r.json() if r.text else None
                    except Exception:
                        body = None
                    enrolled_now = _apply_user_status(quest, body)
                    if not enrolled_now:
                        self._refresh_single_quest_sync(quest)
                    return True, r.status_code

                err_preview = (r.text or "")[:300]
                if r.status_code == 401:
                    logger.warning(f"[ENROLL] Discord trả về 401 Unauthorized khi enroll quest {qid}: {err_preview}")
                    return False, 401
                if r.status_code == 400 and "captcha" in err_preview.lower():
                    logger.warning(f"[ENROLL] Quest {qid} yêu cầu Captcha khi enroll: {err_preview}")
                    if NONECAP_API_KEY:
                        try:
                            cap_data = r.json() if r.text else {}
                        except Exception:
                            cap_data = {}
                        sitekey = str(cap_data.get("captcha_sitekey") or "")
                        rqdata = str(cap_data.get("captcha_rqdata") or "")
                        rqtoken = str(cap_data.get("captcha_rqtoken") or "")
                        if sitekey:
                            logger.info(f"[ENROLL] Đang giải hCaptcha cho quest {qid} bằng NoneCap...")
                            cap_token, solved_ua, solve_id = _solve_hcaptcha_nonecap_sync(
                                sitekey=sitekey,
                                rqdata=rqdata,
                                url="https://discord.com/quest-home",
                                user_agent=DESKTOP_UA,
                            )
                            if cap_token:
                                retry_headers = {
                                    "Referer": "https://discord.com/quest-home",
                                    "X-Captcha-Key": cap_token,
                                }
                                if rqtoken:
                                    retry_headers["X-Captcha-Rqtoken"] = rqtoken
                                if solved_ua:
                                    retry_headers["User-Agent"] = solved_ua
                                r_cap = self.api.post(f"/quests/{qid}/enroll", payload, headers=retry_headers)
                                last_status = r_cap.status_code
                                if r_cap.status_code in (200, 201, 204):
                                    try:
                                        body = r_cap.json() if r_cap.text else None
                                    except Exception:
                                        body = None
                                    enrolled_now = _apply_user_status(quest, body)
                                    if not enrolled_now:
                                        self._refresh_single_quest_sync(quest)
                                    return True, r_cap.status_code
                                _report_nonecap_feedback_sync(solve_id, "rejected", f"discord-enroll-http-{r_cap.status_code}")
                                logger.warning(f"[ENROLL] Thử lại enroll sau NoneCap thất bại (HTTP {r_cap.status_code}): {(r_cap.text or '')[:200]}")
                    return False, 400

                logger.warning(f"[ENROLL] Enroll quest {qid} thất bại (attempt {attempt}, location={loc}, HTTP {r.status_code}): {err_preview}")
                if r.status_code == 400 and attempt == 1:
                    fresh = self._refresh_single_quest_sync(quest)
                    raw_meta = _get(fresh, "traffic_metadata_raw", "trafficMetadataRaw") or raw_meta
                    sealed_meta = _get(fresh, "traffic_metadata_sealed", "trafficMetadataSealed") or sealed_meta
                    time.sleep(random.uniform(1.0, 2.0))
                    continue
                return False, r.status_code
            except Exception as e:
                logger.error(f"[ENROLL] Lỗi kết nối khi enroll quest {qid}: {e}")
                return False, 0
        return False, last_status

    def _enroll_and_refresh_sync(self, quest: dict) -> tuple[bool, dict]:
        """Enroll one quest and refresh its user status for the worker task."""
        if is_enrolled(quest) or is_completed(quest):
            return True, quest

        ok, status_code = self._enroll_quest_with_status_sync(quest)
        if not ok:
            return False, quest

        if not is_enrolled(quest):
            refreshed = self._refresh_single_quest_sync(quest)
            if isinstance(refreshed, dict) and is_enrolled(refreshed):
                return True, refreshed
        return True, quest

    def _auto_accept_sync(self, quests: list) -> list:
        unaccepted = [q for q in quests if not is_enrolled(q) and not is_completed(q) and is_completable(q)]
        logger.info(f"[AUTO_ACCEPT] {len(unaccepted)} quest cần enroll / {len(quests)} tổng")
        for q in unaccepted:
            name = get_quest_name(q)
            logger.info(f"[AUTO_ACCEPT] Enrolling: {name!r}")
            ok = self._enroll_quest_sync(q)
            logger.info(f"[AUTO_ACCEPT] Enroll {name!r}: {'OK' if ok else 'FAIL'}")
            time.sleep(random.uniform(4, 8))
        if unaccepted:
            time.sleep(random.uniform(4, 7))
            return self._fetch_quests_sync()
        return quests

    async def complete_video_async(self, quest: dict, progress_cb=None) -> bool:
        loop = asyncio.get_event_loop()
        qid = quest["id"]
        seconds_needed = get_seconds_needed(quest)
        seconds_done = get_seconds_done(quest)
        enrolled_at_str = get_enrolled_at(quest)
        if enrolled_at_str:
            enrolled_ts = dt.datetime.fromisoformat(enrolled_at_str.replace("Z", "+00:00")).timestamp()
        else:
            enrolled_ts = time.time()
        max_future = 10
        speed = 7
        last_report_pct = -1

        while seconds_done < seconds_needed and self.running:
            max_allowed = (time.time() - enrolled_ts) + max_future
            diff = max_allowed - seconds_done
            timestamp = seconds_done + speed
            if diff >= speed:
                payload = {"timestamp": min(seconds_needed, timestamp + random.random())}
                fn = functools.partial(self.api.post, f"/quests/{qid}/video-progress", payload)
                r = await loop.run_in_executor(None, fn)
                if r.status_code == 200:
                    body = r.json()
                    if body.get("completed_at"):
                        if progress_cb: await progress_cb(100)
                        return True
                    seconds_done = min(seconds_needed, timestamp)
                elif r.status_code == 429:
                    retry_after = r.json().get("retry_after", 5)
                    await asyncio.sleep(retry_after + 1)
                    continue
            pct = int(min(100, seconds_done / seconds_needed * 100)) if seconds_needed else 0
            if progress_cb and pct >= last_report_pct + 10:
                await progress_cb(pct)
                last_report_pct = pct
            if timestamp >= seconds_needed: break
            await asyncio.sleep(random.uniform(5.5, 7.5))

        fn = functools.partial(self.api.post, f"/quests/{qid}/video-progress", {"timestamp": seconds_needed})
        await loop.run_in_executor(None, fn)
        if progress_cb: await progress_cb(100)
        return True

    async def complete_heartbeat_async(self, quest: dict, progress_cb=None) -> bool:
        loop = asyncio.get_event_loop()
        qid = quest["id"]
        task_type = get_task_type(quest)
        seconds_needed = get_seconds_needed(quest)
        seconds_done = get_seconds_done(quest)
        pid = random.randint(1000, 30000)
        last_report_pct = -1

        while seconds_done < seconds_needed and self.running:
            payload = {"stream_key": f"call:0:{pid}", "terminal": False}
            fn = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", payload)
            r = await loop.run_in_executor(None, fn)
            if r.status_code == 200:
                body = r.json()
                progress_data = body.get("progress", {})
                if progress_data and task_type in progress_data:
                    seconds_done = progress_data[task_type].get("value", seconds_done)
                pct = int(min(100, seconds_done / seconds_needed * 100)) if seconds_needed else 0
                if progress_cb and pct >= last_report_pct + 5:
                    await progress_cb(pct)
                    last_report_pct = pct
                if body.get("completed_at") or seconds_done >= seconds_needed:
                    fn2 = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", {"stream_key": f"call:0:{pid}", "terminal": True})
                    await loop.run_in_executor(None, fn2)
                    if progress_cb: await progress_cb(100)
                    return True
            elif r.status_code == 429:
                retry_after = r.json().get("retry_after", 10)
                await asyncio.sleep(retry_after + 1)
                continue
            await asyncio.sleep(HEARTBEAT_INTERVAL + random.uniform(-5, 8))

        fn2 = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", {"stream_key": f"call:0:{pid}", "terminal": True})
        await loop.run_in_executor(None, fn2)
        if progress_cb: await progress_cb(100)
        return True

    async def complete_activity_async(self, quest: dict, progress_cb=None) -> bool:
        """Complete Activity quests (PLAY_ACTIVITY, ACHIEVEMENT_IN_ACTIVITY) via native heartbeat."""
        loop = asyncio.get_event_loop()
        qid = str(quest["id"])
        task_type = get_task_type(quest) or "PLAY_ACTIVITY"
        seconds_needed = get_seconds_needed(quest)
        if not seconds_needed:
            seconds_needed = 1
        seconds_done = get_seconds_done(quest)
        stream_key = "call:1:1"
        application_id = str(((quest.get("config", {}) or {}).get("application", {}) or {}).get("id", ""))
        last_report_pct = -1
        consecutive_errors = 0
        completed = (seconds_needed > 0 and seconds_done >= seconds_needed) or is_completed(quest)

        logger.info(f"[QUEST] Starting activity quest '{qid}' (task={task_type}, app_id={application_id})")

        try:
            while not completed and self.running:
                payload = {
                    "stream_key": stream_key,
                    "application_id": application_id,
                    "terminal": False,
                }
                fn = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", payload)
                try:
                    r = await loop.run_in_executor(None, fn)
                    if r.status_code == 200:
                        consecutive_errors = 0
                        body = r.json()
                        progress_data = body.get("progress", {}) or {}
                        if task_type in progress_data:
                            seconds_done = progress_data[task_type].get("value", seconds_done)
                        elif "PLAY_ACTIVITY" in progress_data:
                            seconds_done = progress_data["PLAY_ACTIVITY"].get("value", seconds_done)

                        user_status = body.get("user_status", {}) or {}
                        is_done = (
                            body.get("completed_at") is not None
                            or user_status.get("completed_at") is not None
                            or (seconds_needed > 0 and seconds_done >= seconds_needed)
                        )
                        if is_done:
                            completed = True
                            logger.info(f"[QUEST] Activity quest '{qid}' completed immediately! (completed_at={body.get('completed_at') or user_status.get('completed_at')})")
                            if progress_cb:
                                await progress_cb(100)
                            break

                        pct = int(min(100, seconds_done / seconds_needed * 100)) if seconds_needed else 0
                        if progress_cb and pct >= last_report_pct + 5:
                            await progress_cb(pct)
                            last_report_pct = pct
                    elif r.status_code == 429:
                        retry_after = r.json().get("retry_after", 10)
                        await asyncio.sleep(retry_after + 1)
                        continue
                    else:
                        consecutive_errors += 1
                        if consecutive_errors >= 5:
                            raise RuntimeError(f"Activity heartbeat trả về HTTP {r.status_code}")
                except Exception as e:
                    consecutive_errors += 1
                    if consecutive_errors >= 5:
                        raise RuntimeError(f"Activity heartbeat thất bại: {e}")

                if not completed:
                    await asyncio.sleep(HEARTBEAT_INTERVAL + random.uniform(-5, 8))
        finally:
            terminal_payload = {
                "stream_key": stream_key,
                "application_id": application_id,
                "terminal": True,
            }
            try:
                fn2 = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", terminal_payload)
                await loop.run_in_executor(None, fn2)
            except Exception:
                logger.debug("[QUEST] Không gửi được terminal heartbeat cho activity %s", qid, exc_info=True)

        if not completed:
            return False
        if progress_cb:
            await progress_cb(100)
        return True

    async def complete_platform_activity_async(self, quest: dict, progress_cb=None) -> bool:
        """Complete Desktop/Xbox/PlayStation game quests through application heartbeats."""
        loop = asyncio.get_event_loop()
        qid = quest["id"]
        task_type = get_task_type(quest) or "PLAY_ON_DESKTOP"
        seconds_needed = get_seconds_needed(quest)
        seconds_done = get_seconds_done(quest)
        application_id = str((quest.get("config", {}).get("application") or {}).get("id", ""))
        last_report_pct = -1
        completed = (seconds_needed > 0 and seconds_done >= seconds_needed) or is_completed(quest)

        if not application_id:
            raise RuntimeError(f"Quest {qid} thiếu application_id")

        try:
            while not completed and self.running:
                payload = {
                    "application_id": application_id,
                    "terminal": False,
                }
                fn = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", payload)
                r = await loop.run_in_executor(None, fn)
                if r.status_code == 200:
                    body = r.json()
                    progress_data = body.get("progress", {}) or {}
                    if task_type in progress_data:
                        seconds_done = progress_data[task_type].get("value", seconds_done)

                    # Game Quests Instant Completion (Valorant / 1-Heartbeat quests):
                    # Check immediately if res contains completed_at or quest is completed after the first heartbeat
                    user_status = body.get("user_status", {}) or {}
                    is_done = (
                        body.get("completed_at") is not None
                        or user_status.get("completed_at") is not None
                        or (seconds_needed > 0 and seconds_done >= seconds_needed)
                    )
                    if is_done:
                        completed = True
                        logger.info(f"[QUEST] Game quest '{qid}' ({task_type}) instant completed / reached target! (completed_at={body.get('completed_at') or user_status.get('completed_at')})")
                        if progress_cb:
                            await progress_cb(100)
                        break

                    pct = int(min(100, seconds_done / seconds_needed * 100)) if seconds_needed else 0
                    if progress_cb and pct >= last_report_pct + 5:
                        await progress_cb(pct)
                        last_report_pct = pct
                elif r.status_code == 429:
                    retry_after = r.json().get("retry_after", 10)
                    await asyncio.sleep(retry_after + 1)
                    continue
                else:
                    raise RuntimeError(f"Heartbeat {task_type} trả về HTTP {r.status_code}")

                if not completed:
                    await asyncio.sleep(HEARTBEAT_INTERVAL + random.uniform(-5, 8))
        finally:
            terminal_payload = {
                "application_id": application_id,
                "terminal": True,
            }
            try:
                fn2 = functools.partial(self.api.post, f"/quests/{qid}/heartbeat", terminal_payload)
                await loop.run_in_executor(None, fn2)
            except Exception:
                logger.debug("[QUEST] Không gửi được terminal heartbeat cho %s", qid, exc_info=True)

        if not completed:
            return False
        if progress_cb:
            await progress_cb(100)
        return True

    async def complete_achievement_in_activity_async(self, quest: dict, progress_cb=None) -> bool:
        """Complete ACHIEVEMENT_IN_ACTIVITY via Discord Says activity proxy."""
        loop = asyncio.get_event_loop()
        qid = str(quest["id"])
        app_id = str(((quest.get("config", {}) or {}).get("application", {}) or {}).get("id", ""))
        quest_name = get_quest_name(quest)
        target = get_seconds_needed(quest) or 1

        logger.info(f"[ACHIEVEMENT] Bắt đầu tự động hoàn thành '{quest_name}' (app_id={app_id}, target={target})...")
        if progress_cb:
            await progress_cb(10)

        try:
            # 1. Authorize OAuth2
            oauth_params = urlencode({
                "response_type": "code",
                "client_id": app_id,
                "scope": "identify applications.commands applications.entitlements",
                "state": ""
            })
            oauth_body = {
                "permissions": "0",
                "authorize": True,
                "integration_type": 1,
                "location_context": {
                    "guild_id": "10000",
                    "channel_id": "10000",
                    "channel_type": 10000
                }
            }
            r_auth = await loop.run_in_executor(
                None,
                functools.partial(self.api.post, f"/oauth2/authorize?{oauth_params}", oauth_body)
            )
            if r_auth.status_code != 200:
                raise RuntimeError(f"OAuth authorize HTTP {r_auth.status_code}: {r_auth.text}")

            auth_data = r_auth.json()
            location = auth_data.get("location", "")
            parsed_loc = urlparse(location)
            q_params = parse_qs(parsed_loc.query)
            auth_code = q_params.get("code", [None])[0]
            if not auth_code:
                raise RuntimeError(f"Không nhận được authorization code từ OAuth2: {auth_data}")

            # 2. Proxy ticket
            r_ticket = await loop.run_in_executor(
                None,
                functools.partial(self.api.post, f"/applications/{app_id}/proxy-tickets", {})
            )
            if r_ticket.status_code != 200:
                raise RuntimeError(f"Proxy ticket HTTP {r_ticket.status_code}: {r_ticket.text}")
            ticket = r_ticket.json().get("ticket")
            if not ticket:
                raise RuntimeError("Proxy ticket rỗng từ Discord")

            # 3. Construct Referrer
            referrer_params = urlencode({
                "instance_id": "example-cl-instance",
                "platform": "desktop",
                "discord_proxy_ticket": ticket
            })
            referrer = f"https://{app_id}.discordsays.com/?{referrer_params}"

            headers = {
                "Content-Type": "application/json",
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9175 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36",
                "X-Discord-Quest-ID": qid,
                "Referer": referrer
            }

            # 4. Authorize with discordsays
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"https://{app_id}.discordsays.com/.proxy/acf/authorize",
                    json={"code": auth_code},
                    headers=headers
                ) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        raise RuntimeError(f"discordsays authorize HTTP {resp.status}: {text}")
                    acf_auth = await resp.json()
                    activity_token = acf_auth.get("token")
                    if not activity_token:
                        raise RuntimeError(f"Không nhận được token từ discordsays: {acf_auth}")

                for pct in range(30, 90, 30):
                    if progress_cb:
                        await progress_cb(pct)
                    await asyncio.sleep(1)

                # 5. Send quest progress
                headers["X-Auth-Token"] = str(activity_token)
                async with session.post(
                    f"https://{app_id}.discordsays.com/.proxy/acf/quest/progress",
                    json={"progress": target, "quest_id": qid},
                    headers=headers
                ) as resp:
                    if resp.status not in (200, 204):
                        text = await resp.text()
                        raise RuntimeError(f"discordsays progress HTTP {resp.status}: {text}")

            if progress_cb:
                await progress_cb(100)
            logger.info(f"[ACHIEVEMENT] ✅ Hoàn thành quest '{quest_name}' thành công!")
            return True
        except Exception as e:
            logger.error(f"[ACHIEVEMENT] Lỗi hoàn thành '{quest_name}': {e}")
            raise

    async def run_once(self, on_quests_found=None, on_quest_start=None, on_quest_progress=None,
                       on_quest_done=None, on_all_done=None):
        self.running = True
        loop = asyncio.get_event_loop()

        # Giữ Gateway mở + lấy cookie phiên (__dcfduid/__sdcfduid) & X-Fingerprint trong suốt lúc quét và enroll
        gw_session = PersistentGateway(self._token, self._build_number)
        try:
            await loop.run_in_executor(None, self.api.bootstrap_cookies)
            gw_ok = await gw_session.start(timeout=20.0)
            logger.info(f"[RUN] Persistent Gateway: {'READY' if gw_ok else 'SKIP/FAIL'}")
            await loop.run_in_executor(None, self.api.ensure_fingerprint)

            quests, quest_countries = await loop.run_in_executor(None, self._scan_all_countries_sync)
            logger.info(f"[RUN] Scan xong: {len(quests)} quests. Bắt đầu xử lý...")

            # 1. Sequential Enroll (Anti-401): giãn nhịp 6-12s khi giữ Gateway mở
            unaccepted = [q for q in quests if not is_enrolled(q) and not is_completed(q) and is_completable(q)]
            if unaccepted:
                logger.info(f"[RUN] Có {len(unaccepted)} quest chưa nhận. Bắt đầu enroll tuần tự (delay 6-12s)...")
                session_refreshed = False
                enrolled_any = False
                for idx, q in enumerate(unaccepted):
                    if not self.running:
                        break
                    name = get_quest_name(q)
                    logger.info(f"[RUN] [Enroll] Đang nhận quest: {name!r}...")
                    ok, status_code = await loop.run_in_executor(None, self._enroll_quest_with_status_sync, q)

                    if not ok and status_code == 401:
                        valid_tok, _ = await loop.run_in_executor(None, self.api.validate_token)
                        if not valid_tok:
                            logger.warning("[RUN] [Enroll] Token không còn hợp lệ (401 ở /users/@me). Dừng enroll.")
                            break
                        if not session_refreshed:
                            session_refreshed = True
                            logger.info("[RUN] [Enroll] Token vẫn hợp lệ, làm mới Cookie + Gateway + Fingerprint và thử lại...")
                            await gw_session.close()
                            gw_session = PersistentGateway(self._token, self._build_number)
                            await loop.run_in_executor(None, lambda: self.api.bootstrap_cookies(force=True))
                            await gw_session.start(timeout=20.0)
                            await loop.run_in_executor(None, lambda: self.api.ensure_fingerprint(force=True))
                            await asyncio.sleep(3.0)
                            ok, status_code = await loop.run_in_executor(None, self._enroll_quest_with_status_sync, q)

                    if ok:
                        enrolled_any = True
                        logger.info(f"[RUN] [Enroll] ✅ Đã nhận quest: {name!r}")
                    else:
                        logger.warning(f"[RUN] [Enroll] ⚠️ Không thể tự động nhận quest {name!r} (HTTP {status_code}).")

                    if idx < len(unaccepted) - 1 and self.running:
                        await asyncio.sleep(random.uniform(6.0, 12.0))

                if enrolled_any and self.running:
                    await asyncio.sleep(random.uniform(1.5, 3.0))
                    refreshed_quests = await loop.run_in_executor(None, self._fetch_quests_sync)
                    if refreshed_quests:
                        local_by_id = {str(q.get("id")): q for q in quests}
                        for rq in refreshed_quests:
                            lq = local_by_id.get(str(rq.get("id")))
                            if lq and is_enrolled(lq) and not is_enrolled(rq):
                                _apply_user_status(rq, get_user_status(lq))
                        quests = refreshed_quests

            # Hiển thị danh sách sau khi đã enroll tuần tự
            all_infos = [
                QuestInfo(q, countries=quest_countries.get(str(q.get("id")), set()))
                for q in quests
            ]
            if on_quests_found:
                await on_quests_found(all_infos)

            self.all_infos = all_infos

            # 2. Xử lý các quest: Quests đã enroll thành công vs Quests không thể enroll
            to_do = [
                (q, QuestInfo(q, countries=quest_countries.get(str(q.get("id")), set())))
                for q in quests
                if not is_completed(q) and is_completable(q)
            ]

            results: list[QuestResult] = []
            actionable = []

            for q, qi in to_do:
                if not is_enrolled(q):
                    # Handle 401 on enroll gracefully without terminating valid quests
                    logger.warning(f"[RUN] Quest '{qi.name}' chưa nhận được trên Discord. Bỏ qua để không ảnh hưởng các quest khác.")
                    res = QuestResult(qi, "FAILED", "Cần nhận trên Discord")
                    results.append(res)
                    if on_quest_done:
                        await on_quest_done(qi, res)
                else:
                    actionable.append((q, qi))

            logger.info(f"[RUN] {len(actionable)} quest đã nhận sẵn sàng chạy. {len(results)} quest bị bỏ qua do chưa enroll.")

            async def _run_single(q, qi, first: bool = False):
                if not self.running: return
                # Delay nhỏ 0.5s cho event loop thở, stagger thực sự đã được xử lý ở _run_one
                await asyncio.sleep(0.5)
                if not self.running: return
                if on_quest_start: await on_quest_start(qi)

                task_type = get_task_type(q)
                async def _progress(pct, _qi=qi):
                    if on_quest_progress: await on_quest_progress(_qi, pct)

                try:
                    if not is_enrolled(q):
                        enrolled, worker_quest = await loop.run_in_executor(
                            None,
                            self._enroll_and_refresh_sync,
                            q,
                        )
                        if not enrolled:
                            raise RuntimeError("Không enroll được quest (Cần nhận trên Discord)")
                        q = worker_quest
                    task_type = get_task_type(q)

                    if task_type in ("WATCH_VIDEO", "WATCH_VIDEO_ON_MOBILE"):
                        completed = await self.complete_video_async(q, progress_cb=_progress)
                    elif task_type in ("PLAY_ON_DESKTOP", "PLAY_ON_DESKTOP_V2", "PLAY_ON_XBOX", "PLAY_ON_PLAYSTATION"):
                        completed = await self.complete_platform_activity_async(q, progress_cb=_progress)
                    elif task_type == "STREAM_ON_DESKTOP":
                        completed = await self.complete_heartbeat_async(q, progress_cb=_progress)
                    elif task_type == "PLAY_ACTIVITY":
                        completed = await self.complete_activity_async(q, progress_cb=_progress)
                    elif task_type == "ACHIEVEMENT_IN_ACTIVITY":
                        completed = await self.complete_achievement_in_activity_async(q, progress_cb=_progress)
                    else:
                        raise RuntimeError(f"Chưa hỗ trợ task type {task_type or '?'}")
                    if completed is False:
                        if not self.running:
                            return
                        raise RuntimeError(f"Không hoàn thành được task type {task_type or '?'}")
                    result = QuestResult(qi, "COMPLETED")
                except Exception as e:
                    result = QuestResult(qi, "FAILED", str(e))
                results.append(result)
                if on_quest_done: await on_quest_done(qi, result)

            # PATCH MODE: Mỗi patch 7 nhiệm vụ, tối đa 7 phút sẽ mở patch tiếp theo:
            # 1. Sau 7 phút patch hiện tại chưa xong -> vẫn mở patch tiếp theo chạy song song
            # 2. Chưa tới 7 phút mà patch hiện tại đã xong hết -> chạy patch tiếp theo luôn
            PATCH_SIZE = self.QUEST_BATCH_SIZE  # 7 nhiệm vụ mỗi patch
            PATCH_DELAY = self.QUEST_BATCH_COOLDOWN_SECONDS  # 7 * 60 = 420 giây
            STAGGER_MIN = 2.0
            STAGGER_MAX = 5.0
            patches = [actionable[i:i + PATCH_SIZE] for i in range(0, len(actionable), PATCH_SIZE)]
            logger.info(
                f"[RUN] 📦 PATCH MODE: Chia {len(actionable)} quest thành {len(patches)} patch "
                f"({PATCH_SIZE} nhiệm vụ/patch, tối đa {int(PATCH_DELAY // 60)} phút mở patch tiếp)"
            )

            all_tasks: list[asyncio.Task] = []

            async def _run_one(q, qi, global_idx, start_delay_sec: float = 0.0):
                if not self.running:
                    return
                if start_delay_sec > 0:
                    steps = int(start_delay_sec * 10)
                    for _ in range(steps):
                        if not self.running:
                            return
                        await asyncio.sleep(0.1)
                if not self.running:
                    return
                task_t = get_task_type(q) or "?"
                logger.info(f"[RUN] ⚡ [{global_idx + 1}/{len(actionable)}] Bắt đầu: {qi.name} ({task_t})")
                await _run_single(q, qi, first=(global_idx == 0))

            try:
                global_offset = 0
                for p_idx, patch in enumerate(patches):
                    if not self.running:
                        break
                    logger.info(
                        f"[RUN] ▶ Patch {p_idx + 1}/{len(patches)}: Khởi chạy {len(patch)} nhiệm vụ..."
                    )
                    patch_tasks: list[asyncio.Task] = []
                    stagger_delay = 0.0
                    for local_idx, (q, qi) in enumerate(patch):
                        if not self.running:
                            break
                        if local_idx > 0:
                            stagger_delay += random.uniform(STAGGER_MIN, STAGGER_MAX)
                        t = asyncio.create_task(
                            _run_one(q, qi, global_offset + local_idx, start_delay_sec=stagger_delay)
                        )
                        patch_tasks.append(t)
                        all_tasks.append(t)

                    global_offset += len(patch)

                    # Nếu còn patch tiếp theo: chờ patch hiện tại xong hết HOẶC đủ 7 phút (cái nào đến trước)
                    if p_idx < len(patches) - 1 and patch_tasks and self.running:
                        deadline = loop.time() + PATCH_DELAY
                        while self.running:
                            pending = [t for t in patch_tasks if not t.done()]
                            if not pending:
                                logger.info(
                                    f"[RUN] ✅ Patch {p_idx + 1}/{len(patches)} đã xong sớm — bắt đầu Patch {p_idx + 2} luôn!"
                                )
                                break
                            remaining = deadline - loop.time()
                            if remaining <= 0:
                                logger.info(
                                    f"[RUN] ⏰ Đã đủ {int(PATCH_DELAY // 60)} phút (Patch {p_idx + 1} còn {len(pending)} quest chưa xong) — mở tiếp Patch {p_idx + 2} chạy song song!"
                                )
                                break
                            await asyncio.wait(
                                pending,
                                timeout=min(1.0, remaining),
                                return_when=asyncio.ALL_COMPLETED,
                            )

                # Chờ toàn bộ nhiệm vụ ở tất cả các patch hoàn tất
                if all_tasks:
                    await asyncio.gather(*all_tasks, return_exceptions=True)
            except asyncio.CancelledError:
                logger.info("[RUN] Phiên chạy quest đã bị dừng. Đang hủy các tác vụ con...")
                for t in all_tasks:
                    if not t.done():
                        t.cancel()
                raise

        finally:
            await gw_session.close()

        if on_all_done: await on_all_done(all_infos, results)
        self.running = False

    def stop(self):
        self.running = False
        if self.task and not self.task.done():
            self.task.cancel()

    def close(self):
        self.running = False
        self.api.close()
        self._token = ""
        self.all_infos.clear()
        self.results.clear()
        self.dm_messages.clear()
        self.discord_user = None

# ── Gateway Touch & Persistent Gateway ───────────────────────────────────────
_GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"

class PersistentGateway:
    """Giữ kết nối WebSocket Discord Gateway (có heartbeat) trong suốt lúc quét & enroll."""
    def __init__(self, token: str, build_num: int):
        self.token = token
        self.build_num = build_num or 670026
        self._ws = None
        self._task: Optional[asyncio.Task] = None
        self._hb_task: Optional[asyncio.Task] = None
        self._ready_event = asyncio.Event()
        self._ready_ok = False
        self._seq: Optional[int] = None
        self._closed = False

    async def start(self, timeout: float = 20.0) -> bool:
        self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=timeout)
            return self._ready_ok
        except asyncio.TimeoutError:
            return False

    async def _run(self):
        props = {
            "os": "Windows", "browser": "Discord Client", "device": "",
            "system_locale": "en-US", "browser_user_agent": DESKTOP_UA,
            "browser_version": "32.2.7", "os_version": "10.0.26100",
            "referrer": "", "referring_domain": "",
            "referrer_current": "", "referring_domain_current": "",
            "release_channel": "stable", "client_build_number": self.build_num,
            "client_event_source": None,
        }
        try:
            async with websockets.connect(
                _GATEWAY_URL,
                additional_headers={"User-Agent": DESKTOP_UA},
                origin="https://discord.com",
                user_agent_header=None,
                compression=None,
                ping_interval=None, ping_timeout=None,
                open_timeout=12, close_timeout=5,
            ) as ws:
                self._ws = ws
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
                hello = json.loads(raw)
                if hello.get("op") != 10:
                    self._ready_event.set()
                    return
                hb_interval = float(hello.get("d", {}).get("heartbeat_interval", 41250)) / 1000.0

                async def _hb_loop():
                    await asyncio.sleep(random.uniform(1.0, min(5.0, hb_interval)))
                    while not self._closed:
                        try:
                            await ws.send(json.dumps({"op": 1, "d": self._seq}))
                        except Exception:
                            break
                        await asyncio.sleep(hb_interval)

                self._hb_task = asyncio.create_task(_hb_loop())
                identify = {
                    "op": 2,
                    "d": {
                        "token": self.token,
                        "properties": props,
                        "presence": {"status": "online", "since": 0, "activities": [], "afk": False},
                        "compress": False,
                    },
                }
                await ws.send(json.dumps(identify))

                async for frame in ws:
                    if self._closed:
                        break
                    data = json.loads(frame)
                    if data.get("s") is not None:
                        self._seq = data["s"]
                    op, t = data.get("op"), data.get("t")
                    if op == 0 and t == "READY":
                        self._ready_ok = True
                        self._ready_event.set()
                    elif op == 1:
                        await ws.send(json.dumps({"op": 1, "d": self._seq}))
                    elif op == 9:
                        self._ready_event.set()
                        break
        except Exception as e:
            logger.debug(f"[GATEWAY] Persistent gateway kết thúc: {e}")
        finally:
            self._ready_event.set()
            if self._hb_task and not self._hb_task.done():
                self._hb_task.cancel()

    async def close(self):
        self._closed = True
        if self._hb_task and not self._hb_task.done():
            self._hb_task.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._task and not self._task.done():
            self._task.cancel()

async def gateway_touch(token: str, timeout: int = 45, force_enroll_ids: Optional[list] = None) -> bool:
    gateway_url = os.getenv("GATEWAY_TOUCH_URL", "").strip()
    gw_secret = os.getenv("GATEWAY_TOUCH_SECRET", "coc-gateway-secret").strip()

    if gateway_url:
        try:
            payload = {"token": token}
            if force_enroll_ids: payload["forceEnrollIds"] = force_enroll_ids
            async with aiohttp.ClientSession() as _s:
                async with _s.post(gateway_url, json=payload,
                                   headers={"x-gateway-secret": gw_secret, "Content-Type": "application/json"},
                                   timeout=aiohttp.ClientTimeout(total=timeout)) as _r:
                    _data = await _r.json()
                    if _data.get("success"):
                        uname = _data.get("username", "?")
                        logger.info(f"[GATEWAY] ✅ READY via API! user={uname}")
                        for qid, er in (_data.get("enrollResults") or {}).items():
                            logger.info(f"[GATEWAY] enroll {qid}: GET={er.get('get')} ENROLL={er.get('enroll')} {er.get('enrollBody','')[:100]}")
                        return True
                    else:
                        err = _data.get("error", "unknown")
                        logger.warning(f"[GATEWAY] API endpoint thất bại: {err}")
                        return False
        except Exception as _e:
            logger.error(f"[GATEWAY] API endpoint lỗi: {_e} — thử local fallback...")

    _UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "discord/1.0.9175 Chrome/128.0.6613.186 Electron/32.2.7 Safari/537.36")
    _IDENTIFY_PROPS = {"os": "Windows", "browser": "Discord Client", "device": "",
                       "system_locale": "en-US", "browser_user_agent": _UA,
                       "browser_version": "32.2.7", "os_version": "10.0.26100",
                       "referrer": "", "referring_domain": "", "referrer_current": "",
                       "referring_domain_current": "", "release_channel": "stable",
                       "client_build_number": build_number if build_number else 670026, "client_event_source": None}

    gw_url = _GATEWAY_URL
    try:
        async with aiohttp.ClientSession() as _s:
            async with _s.get(f"{API_BASE}/gateway", headers={"Authorization": token, "User-Agent": _UA},
                              timeout=aiohttp.ClientTimeout(total=8)) as _r:
                if _r.status == 200:
                    _d = await _r.json()
                    base = _d.get("url", "wss://gateway.discord.gg")
                    gw_url = f"{base}?v=10&encoding=json"
                    logger.info(f"[GATEWAY] Gateway URL: {gw_url}")
    except Exception as _e:
        logger.warning(f"[GATEWAY] Không lấy được gateway URL: {_e} — dùng mặc định")

    try:
        async with websockets.connect(gw_url,
                                      additional_headers={"User-Agent": _UA},
                                      origin="https://discord.com",
                                      user_agent_header=None,
                                      compression=None,
                                      ping_interval=None, ping_timeout=None,
                                      open_timeout=12, close_timeout=5) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            hello = json.loads(raw)
            if hello.get("op") != 10:
                logger.warning(f"[GATEWAY] Unexpected op={hello.get('op')}, expected 10")
                return False

            logger.info("[GATEWAY] Nhận HELLO ✓ — gửi IDENTIFY...")
            identify = {"op": 2, "d": {"token": token, "properties": _IDENTIFY_PROPS,
                                       "presence": {"status": "online", "since": 0, "activities": [], "afk": False},
                                       "compress": False}}
            await ws.send(json.dumps(identify))
            logger.info("[GATEWAY] Đã gửi IDENTIFY, chờ READY...")

            deadline = asyncio.get_event_loop().time() + timeout
            while asyncio.get_event_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError: break
                except websockets.ConnectionClosed as e:
                    logger.error(f"[GATEWAY] Kết nối bị đóng: code={e.code} reason={e.reason!r}")
                    return False

                data = json.loads(raw)
                op, t = data.get("op"), data.get("t")
                logger.debug(f"[GATEWAY] op={op} t={t}")

                if op == 0 and t == "READY":
                    uname = data.get("d", {}).get("user", {}).get("username", "?")
                    logger.info(f"[GATEWAY] ✅ READY! user={uname} — IP đã được Discord ghi nhận.")
                    await ws.close()
                    return True
                if op == 9:
                    can_resume = data.get("d", False)
                    logger.warning(f"[GATEWAY] ❌ Invalid Session (resumable={can_resume}) — token lỗi hoặc bị throttle.")
                    return False
            logger.warning("[GATEWAY] Timeout chờ READY")
            return False
    except Exception as e:
        logger.error(f"[GATEWAY] Lỗi kết nối: {type(e).__name__}: {e}")
        return False

# ─────────────────────────────────────────────────────────────────────────────
#  BOT CHÍNH
# ─────────────────────────────────────────────────────────────────────────────

intents = discord.Intents.default()
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# ── Event: on_ready ──────────────────────────────────────────────────────────
@bot.event
async def on_ready():
    global build_number
    load_all()
    logger.info(f"✅ Bot online: {bot.user} (ID: {bot.user.id})")

    bot.add_view(PanelView())
    bot.add_view(TermsView())
    bot.add_view(MethodSelectView())

    loop = asyncio.get_event_loop()
    build_number = await loop.run_in_executor(None, fetch_latest_build_number)
    logger.info(f"✅ Build number: {build_number}")

    try:
        synced = await tree.sync()
        logger.info(f"✅ Synced {len(synced)} command(s): {[c.name for c in synced]}")
    except Exception as e:
        logger.error(f"❌ Sync lỗi: {e}")

    await _refresh_saved_panels()
    await _update_presence()
    bot.loop.create_task(_presence_loop())

async def _refresh_saved_panels():
    for guild_id, config in guild_config.items():
        channel_id = config.get("quest_channel")
        message_id = config.get("panel_message_id")
        if not channel_id or not message_id:
            continue

        channel = bot.get_channel(int(channel_id))
        if channel is None:
            continue

        try:
            panel_message = await channel.fetch_message(int(message_id))
            await panel_message.edit(view=PanelView())
            logger.info(f"[PANEL] Đã cập nhật panel Quest cho guild {guild_id}")
        except discord.NotFound:
            logger.warning(f"[PANEL] Không tìm thấy panel message {message_id} ở guild {guild_id}")
        except Exception as e:
            logger.warning(f"[PANEL] Không thể cập nhật panel ở guild {guild_id}: {e}")

async def _update_presence():
    try:
        guilds = bot.guilds
        total = sum(g.member_count or 0 for g in guilds)
        await bot.change_presence(activity=discord.Activity(
            type=discord.ActivityType.watching,
            name=f"{len(guilds)} server • {total:,} members",
        ))
    except Exception as e:
        logger.error(f"[PRESENCE] {e}")

async def _presence_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        await asyncio.sleep(7200)
        await _update_presence()

# ── Event: on_guild_join/remove ─────────────────────────────────────────────
@bot.event
async def on_guild_join(guild):
    await _update_presence()

@bot.event
async def on_guild_remove(guild):
    await _update_presence()

# ─────────────────────────────────────────────────────────────────────────────
#  SLASH COMMANDS
# ─────────────────────────────────────────────────────────────────────────────

# Quest
@tree.command(name="setquestchannel", description="Đặt kênh để gửi panel quest (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def setquestchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    await interaction.response.defer(ephemeral=True)
    try:
        gid = str(interaction.guild_id)
        if gid not in guild_config: guild_config[gid] = {}
        guild_config[gid]["quest_channel"] = channel.id
        save_config()

        panel_msg = await channel.send(view=PanelView())
        guild_config[gid]["panel_message_id"] = panel_msg.id
        save_config()

        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['green_check']} Thành công", f"Panel quest đã được gửi vào {channel.mention}!", discord.Color.green()), ephemeral=True)
    except Exception as e:
        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(e), discord.Color.red()), ephemeral=True)

@tree.command(name="setlogquest", description="Đặt kênh để nhận log kết quả quest (Admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def setlogquest(interaction: discord.Interaction, channel: discord.TextChannel):
    await interaction.response.defer(ephemeral=True)
    try:
        gid = str(interaction.guild_id)
        if gid not in guild_config: guild_config[gid] = {}
        guild_config[gid]["log_channel"] = channel.id
        save_config()
        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['green_check']} Thành công", f"Kênh log đã được đặt là {channel.mention}.", discord.Color.green()), ephemeral=True)
    except Exception as e:
        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(e), discord.Color.red()), ephemeral=True)

# ── Error handlers ──────────────────────────────────────────────────────────
@tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    logger.error(f"[TREE_ERROR] {error}")
    try:
        if not interaction.response.is_done():
            await interaction.response.send_message(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(error), discord.Color.red()), ephemeral=True)
        else:
            await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(error), discord.Color.red()), ephemeral=True)
    except Exception: pass

# ─────────────────────────────────────────────────────────────────────────────
#  CÁC VIEW PHỤ TRỢ CHO QUEST
# ─────────────────────────────────────────────────────────────────────────────

class TermsContainer(discord.ui.Container):
    _title = _text(f"## {EMOJIS['warning']} ĐIỀU KHOẢN SỬ DỤNG & CẢNH BÁO RỦI RO\nVui lòng đọc kỹ trước khi sử dụng dịch vụ auto-quest:")
    _sep1 = _sep()
    _s_token = _text(f"{EMOJIS['key']} **Về Token của bạn**\n• Token Discord là chìa khóa tài khoản của bạn\n• Bot chỉ sử dụng token để xử lý nhiệm vụ (quest)\n• Token sẽ bị xóa ngay sau khi hoàn thành\n• Bot không lưu trữ token dưới bất kỳ hình thức nào\n• Lệnh gửi token là ephemeral (chỉ bạn thấy)")
    _sep2 = _sep()
    _s_security = _text(f"{EMOJIS['green_check']} **Cam kết bảo mật**\n• Token chỉ dùng cho mục đích hoàn thành quest\n• Không sử dụng token cho bất kỳ mục đích nào khác\n• Không gửi tin nhắn, thay đổi thông tin tài khoản\n• Không truy cập server, bạn bè hoặc DM của bạn")
    _sep3 = _sep()
    _s_risk = _text(f"{EMOJIS['warning']} **Rủi ro & Miễn trừ trách nhiệm**\n• Việc sử dụng user token có thể vi phạm ToS Discord\n• Tài khoản có thể bị cảnh cáo hoặc khóa bởi Discord\n• Mọi rủi ro bạn tự chịu trách nhiệm\n• Chúng tôi không liên quan đến bất kỳ hậu quả nào\n• Bằng việc nhấn **Đồng ý**, bạn chấp nhận toàn bộ điều khoản trên")
    _sep4 = _sep()
    _s_verify = _text(f"{EMOJIS['locked']} **Xác thực bảo mật**\n• Bot sẽ kiểm tra token có đúng tài khoản của bạn không\n• Không được gửi token hộ người khác\n• Nếu token không khớp User ID → từ chối xử lý")
    _sep5 = _sep()
    _footer = _text("*Auto-Quest Bot • By: Cậu Ông Trời 🌿*")
    _sep6 = _sep()
    _row = discord.ui.ActionRow()

    def __init__(self):
        super().__init__()

    @_row.button(label="Đồng ý điều khoản", style=discord.ButtonStyle.success, emoji=EMOJIS['green_check'], custom_id="terms:agree")
    async def agree(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        uid = interaction.user.id
        token = _pending_tokens.pop(uid, None)
        if not token:
            await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['red_cross']} Hết hạn", "Phiên xác nhận đã hết hạn. Vui lòng nhấn **Auto Quest** lại.", discord.Color.red()))
            return
        if uid in active_sessions and active_sessions[uid].running:
            await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['warning']} Đang chạy", "Bạn đã có phiên đang chạy. Nhấn **Stop Quest** để dừng trước.", discord.Color.orange()))
            return

        await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['magnifier']} Đang xác thực token...", "Vui lòng chờ...", discord.Color.blurple()))
        session = None
        try:
            session = QuestSession(user_id=uid, token=token, build_number=build_number)
            loop = asyncio.get_event_loop()
            valid, user_info = await loop.run_in_executor(None, session.api.validate_token)
            if not valid:
                await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['red_cross']} Token không hợp lệ", "Token bạn nhập không hợp lệ hoặc đã hết hạn.\n\n**Cách lấy token:**\n1. Mở Discord trên trình duyệt\n2. Nhấn F12 → Network tab\n3. Gõ `/api` vào filter\n4. Tìm request bất kỳ → Headers → Authorization", discord.Color.red()))
                session.close()
                return
            discord_user_id = user_info.get("id", "")
            discord_global = user_info.get("global_name") or user_info.get("username", "Unknown")
            if str(uid) != str(discord_user_id):
                await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['stop']} Xác thực thất bại", f"Token này thuộc về tài khoản khác!\n\n**Token thuộc về:** `{discord_global}` (`{discord_user_id}`)\n**Người dùng:** `{interaction.user.display_name}` (`{uid}`)\n\n{EMOJIS['red_cross']} Không được dùng token của người khác!", discord.Color.red()))
                session.close()
                return

            session.username = discord_global
            session.guild_id = interaction.guild_id
            try:
                await interaction.user.create_dm()
            except discord.Forbidden:
                await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['red_cross']} Không thể gửi DM", "Bot không thể gửi tin nhắn riêng cho bạn.\n\nVào **Settings → Privacy & Safety** → bật **Allow direct messages from server members** rồi thử lại.", discord.Color.red()))
                session.close()
                return

            await interaction.edit_original_response(view=_layout(discord.ui.Container(
                discord.ui.Section(
                    _text(f"## {EMOJIS['green_check']} Bắt đầu Auto Quest!\nXin chào **{discord_global}**!\n\n📨 Kiểm tra **tin nhắn riêng (DM)** để theo dõi tiến trình.\n\n👤 **Tài khoản:** `{discord_global}`\n🆔 **User ID:** `{discord_user_id}`\n\n*Dùng nút Stop Quest để dừng bất cứ lúc nào*"),
                    accessory=discord.ui.Thumbnail(interaction.user.display_avatar.url),
                )
            )))
            active_sessions[uid] = session
            session.task = asyncio.create_task(run_quest_session(session, interaction.user))
        except Exception as e:
            logger.error(f"[terms:agree] Lỗi: {e}")
            if session is not None and active_sessions.get(uid) is not session:
                session.close()
            try:
                await interaction.edit_original_response(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi không xác định", f"```{e}```", discord.Color.red()))
            except Exception: pass

    @_row.button(label="Từ chối", style=discord.ButtonStyle.danger, emoji=EMOJIS['red_cross'], custom_id="terms:reject")
    async def reject(self, interaction: discord.Interaction, button: Button):
        _pending_tokens.pop(interaction.user.id, None)
        await interaction.response.edit_message(view=_simple_panel(f"{EMOJIS['stop']} Đã từ chối", "Bạn đã từ chối điều khoản. Không có hành động nào được thực hiện.", discord.Color.orange()))

class TermsView(discord.ui.LayoutView):
    container = TermsContainer()
    def __init__(self):
        super().__init__(timeout=None)

class MethodSelectContainer(discord.ui.Container):
    _title = _text(f"## {EMOJIS['gamepad']} Chọn phương thức Auto Quest\nVui lòng chọn cách bạn muốn xác thực:")
    _sep1 = _sep()
    _desc = _text(f"{EMOJIS['key']} **Token** — Nhập trực tiếp Discord token của bạn\n{EMOJIS['phone']} **QR Code** — Quét mã QR từ Discord App *(không cần nhập token)*")
    _sep2 = _sep()
    _row = discord.ui.ActionRow()

    def __init__(self):
        super().__init__()

    @_row.button(label="Auto Quest bằng Token", style=discord.ButtonStyle.primary, emoji=EMOJIS['key'], custom_id="method:token", disabled=True)
    async def by_token(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(
            view=_simple_panel(f"{EMOJIS['locked']} Tạm khóa", "Chức năng Auto Quest bằng Token hiện đang bị vô hiệu hóa.", discord.Color.orange()),
            ephemeral=True,
        )

    @_row.button(label="Auto Quest bằng QR", style=discord.ButtonStyle.success, emoji=EMOJIS['phone'], custom_id="method:qr")
    async def by_qr(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        asyncio.create_task(_qr_flow_bg(interaction))

class MethodSelectView(discord.ui.LayoutView):
    container = MethodSelectContainer()
    def __init__(self):
        super().__init__(timeout=None)

class TokenModalQuest(Modal, title="Nhập Token Discord"):
    token_input = TextInput(
        label="Token của bạn",
        placeholder="token hoặc 'token' hoặc \"token\" hoặc - token",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=300,
    )

    async def on_submit(self, interaction: discord.Interaction):
        logger.info(f"[TokenModal] Submitted by {interaction.user}")
        await interaction.response.defer(ephemeral=True)
        try:
            raw = self.token_input.value
            token = raw.strip()
            token = re.sub(r"^-\s*", "", token)
            if len(token) >= 2 and token[0] in ('"', "'") and token[-1] == token[0]:
                token = token[1:-1]
            if not token:
                await interaction.followup.send(
                    view=_simple_panel(f"{EMOJIS['red_cross']} Token trống",
                                       "Vui lòng nhập token hợp lệ.",
                                       discord.Color.red()),
                    ephemeral=True
                )
                return
            uid = interaction.user.id
            if uid in active_sessions and active_sessions[uid].running:
                await interaction.followup.send(
                    view=_simple_panel(f"{EMOJIS['warning']} Đang chạy",
                                       "Bạn đã có phiên đang chạy. Nhấn **Stop Quest** để dừng trước.",
                                       discord.Color.orange()),
                    ephemeral=True
                )
                return
            _pending_tokens[uid] = token
            await interaction.followup.send(view=TermsView(), ephemeral=True, wait=True)
        except Exception as e:
            logger.error(f"[TokenModal] Lỗi: {e}", exc_info=True)
            try:
                await interaction.followup.send(
                    view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi",
                                       f"```{e}```",
                                       discord.Color.red()),
                    ephemeral=True
                )
            except Exception:
                pass

# ── NoneCap hCaptcha Solver & QR Flow ────────────────────────────────────────
QR_DEFAULT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

def _make_qr_super_properties(user_agent: str = QR_DEFAULT_UA) -> str:
    obj = {
        "os": "Windows",
        "browser": "Chrome",
        "device": "",
        "system_locale": "en-US",
        "browser_user_agent": user_agent or QR_DEFAULT_UA,
        "browser_version": "124.0.0.0",
        "os_version": "10",
        "referrer": "",
        "referring_domain": "",
        "referrer_current": "",
        "referring_domain_current": "",
        "release_channel": "stable",
        "client_build_number": 351000,
        "client_event_source": None,
    }
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()

async def _warmup_qr_session(sess: CurlSession, user_agent: str = QR_DEFAULT_UA) -> str:
    headers = {
        "User-Agent": user_agent or QR_DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://discord.com",
        "Referer": "https://discord.com/login",
        "X-Super-Properties": _make_qr_super_properties(user_agent),
        "X-Discord-Locale": "en-US",
        "X-Discord-Timezone": "Asia/Ho_Chi_Minh",
    }
    try:
        r = await sess.get("https://discord.com/api/v9/experiments", headers=headers, timeout=8)
        if r.status_code == 200:
            data = r.json()
            return str(data.get("fingerprint") or "")
    except Exception:
        pass
    return ""

def _build_nonecap_payload(sitekey: str, rqdata: str = "", url: str = "https://discord.com/login", user_agent: str = "") -> dict:
    payload: Dict[str, Any] = {
        "type": "hcaptcha_enterprise" if rqdata else "hcaptcha",
        "sitekey": sitekey,
        "url": url,
    }
    if rqdata:
        payload["rqdata"] = rqdata
    if user_agent:
        payload["user_agent"] = user_agent
    return payload

def _report_nonecap_feedback_sync(solve_id: Optional[str], outcome: str = "rejected", reason: str = "") -> None:
    if not NONECAP_API_KEY or not solve_id:
        return
    try:
        item: Dict[str, Any] = {"solve_id": solve_id, "outcome": outcome}
        if reason:
            item["reason"] = reason[:512]
        requests.post(
            f"{NONECAP_API_BASE}/feedback",
            headers={
                "Authorization": f"Bearer {NONECAP_API_KEY}",
                "Content-Type": "application/json",
            },
            json={"feedback": [item]},
            timeout=10,
        )
    except Exception:
        pass

async def _report_nonecap_feedback(solve_id: Optional[str], outcome: str = "rejected", reason: str = "") -> None:
    if not NONECAP_API_KEY or not solve_id:
        return
    try:
        item: Dict[str, Any] = {"solve_id": solve_id, "outcome": outcome}
        if reason:
            item["reason"] = reason[:512]
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            await sess.post(
                f"{NONECAP_API_BASE}/feedback",
                headers={
                    "Authorization": f"Bearer {NONECAP_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={"feedback": [item]},
            )
    except Exception:
        pass

def _solve_hcaptcha_nonecap_sync(
    sitekey: str,
    rqdata: str = "",
    url: str = "https://discord.com",
    user_agent: str = "",
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if not NONECAP_API_KEY or not sitekey:
        return None, None, None
    headers = {
        "Authorization": f"Bearer {NONECAP_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = _build_nonecap_payload(sitekey=sitekey, rqdata=rqdata, url=url, user_agent=user_agent)
    try:
        r = requests.post(f"{NONECAP_API_BASE}/solves", params={"wait": 30}, headers=headers, json=payload, timeout=45)
        try:
            solve = r.json()
        except Exception:
            logger.warning(f"[NoneCap] Phản hồi không phải JSON (HTTP {r.status_code})")
            return None, None, None

        if r.status_code not in (200, 201, 202):
            err = solve.get("error") or {}
            logger.warning(f"[NoneCap] Lỗi tạo solve HTTP {r.status_code}: {err.get('code')} - {err.get('message')}")
            return None, None, None

        solve_id = solve.get("id")
        polls = 0
        while (r.status_code == 202 or solve.get("status") in ("pending", "queued", "solving", "processing")) and solve_id and polls < 4:
            polls += 1
            r = requests.get(f"{NONECAP_API_BASE}/solves/{solve_id}", params={"wait": 30}, headers=headers, timeout=45)
            try:
                solve = r.json()
            except Exception:
                return None, None, solve_id
            if r.status_code not in (200, 202):
                err = solve.get("error") or {}
                logger.warning(f"[NoneCap] Lỗi poll solve {solve_id} HTTP {r.status_code}: {err.get('code')} - {err.get('message')}")
                return None, None, solve_id

        token = solve.get("token")
        if token:
            return str(token), solve.get("user_agent"), solve_id
        err = solve.get("error") or {}
        logger.warning(f"[NoneCap] Solve {solve_id} thất bại (status={solve.get('status')}): {err.get('code')} - {err.get('message')}")
        return None, None, solve_id
    except Exception as e:
        logger.warning(f"[NoneCap] Lỗi kết nối: {e}")
        return None, None, None

async def _solve_hcaptcha(
    sitekey: str,
    rqdata: str = "",
    rqtoken: str = "",
    url: str = "https://discord.com",
    user_agent: str = QR_DEFAULT_UA,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    if not NONECAP_API_KEY or not sitekey:
        return None, None, None
    headers = {
        "Authorization": f"Bearer {NONECAP_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = _build_nonecap_payload(sitekey=sitekey, rqdata=rqdata, url=url, user_agent=user_agent)
    timeout = aiohttp.ClientTimeout(total=45)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.post(f"{NONECAP_API_BASE}/solves", params={"wait": 30}, headers=headers, json=payload) as r:
                status_code = r.status
                solve = await r.json(content_type=None)

            if status_code not in (200, 201, 202):
                err = (solve or {}).get("error") or {}
                logger.warning(f"[NoneCap] Lỗi tạo solve HTTP {status_code}: {err.get('code')} - {err.get('message')}")
                return None, None, None

            solve_id = (solve or {}).get("id")
            polls = 0
            while (status_code == 202 or (solve or {}).get("status") in ("pending", "queued", "solving", "processing")) and solve_id and polls < 4:
                polls += 1
                async with sess.get(f"{NONECAP_API_BASE}/solves/{solve_id}", params={"wait": 30}, headers=headers) as r:
                    status_code = r.status
                    solve = await r.json(content_type=None)
                if status_code not in (200, 202):
                    err = (solve or {}).get("error") or {}
                    logger.warning(f"[NoneCap] Lỗi poll solve {solve_id} HTTP {status_code}: {err.get('code')} - {err.get('message')}")
                    return None, None, solve_id

            token = (solve or {}).get("token")
            if token:
                return str(token), (solve or {}).get("user_agent"), solve_id
            err = (solve or {}).get("error") or {}
            logger.warning(f"[NoneCap] Solve {solve_id} thất bại (status={(solve or {}).get('status')}): {err.get('code')} - {err.get('message')}")
            return None, None, solve_id
    except Exception as e:
        logger.warning(f"[NoneCap] Lỗi kết nối: {e}")
        return None, None, None

async def _exchange_ticket(
    ticket: str,
    captcha_key: str = "",
    captcha_rqtoken: str = "",
    captcha_session_id: str = "",
    user_agent: str = "",
    session: Optional[CurlSession] = None,
    fingerprint: str = "",
) -> tuple[int, dict]:
    ua = user_agent or QR_DEFAULT_UA
    body: Dict[str, Any] = {"ticket": ticket}
    if captcha_key:
        body["captcha_key"] = captcha_key
    if captcha_rqtoken:
        body["captcha_rqtoken"] = captcha_rqtoken
    headers = {
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": ua,
        "Origin": "https://discord.com",
        "Referer": "https://discord.com/login",
        "X-Super-Properties": _make_qr_super_properties(ua),
        "X-Discord-Locale": "en-US",
        "X-Discord-Timezone": "Asia/Ho_Chi_Minh",
    }
    if fingerprint:
        headers["X-Fingerprint"] = fingerprint
    if captcha_key:
        headers["X-Captcha-Key"] = captcha_key
    if captcha_rqtoken:
        headers["X-Captcha-Rqtoken"] = captcha_rqtoken
    if captcha_session_id:
        headers["X-Captcha-Session-Id"] = captcha_session_id

    async def _do_post(s: CurlSession) -> tuple[int, dict]:
        resp = await s.post(
            "https://discord.com/api/v9/users/@me/remote-auth/login",
            json=body,
            headers=headers,
            timeout=20,
        )
        try:
            payload = resp.json()
        except Exception:
            payload = {"message": (resp.text or "")[:300]}
        return resp.status_code, payload if isinstance(payload, dict) else {"message": str(payload)}

    if session is not None:
        return await _do_post(session)
    async with CurlSession(impersonate="chrome124") as sess:
        return await _do_post(sess)

async def _qr_flow_bg(interaction: discord.Interaction):
    uid = interaction.user.id
    if uid in active_sessions and active_sessions[uid].running:
        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['warning']} Đang chạy", "Bạn đã có phiên đang chạy. Nhấn **Stop Quest** để dừng trước.", discord.Color.orange()), ephemeral=True)
        return

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_der = private_key.public_key().public_bytes(encoding=serialization.Encoding.DER,
                                                    format=serialization.PublicFormat.SubjectPublicKeyInfo)
    encoded_public_key = base64.b64encode(pub_der).decode()

    def _decrypt(encrypted_b64: str) -> bytes:
        return private_key.decrypt(base64.b64decode(encrypted_b64),
                                   asym_padding.OAEP(mgf=asym_padding.MGF1(algorithm=hashes.SHA256()),
                                                      algorithm=hashes.SHA256(), label=None))

    try:
        uri = "wss://remote-auth-gateway.discord.gg/?v=2"
        extra_headers = {"Origin": "https://discord.com", "User-Agent": QR_DEFAULT_UA}
        async with CurlSession(impersonate="chrome124") as qr_http_sess:
            warmup_task = asyncio.create_task(_warmup_qr_session(qr_http_sess, QR_DEFAULT_UA))
            async with websockets.connect(uri, additional_headers=extra_headers) as ws:
                hello = json.loads(await ws.recv())
                heartbeat_interval = hello["heartbeat_interval"] / 1000.0
                async def _heartbeat():
                    while True:
                        await asyncio.sleep(heartbeat_interval)
                        try: await ws.send(json.dumps({"op": "heartbeat"}))
                        except Exception: break
                hb = asyncio.create_task(_heartbeat())
                try:
                    await ws.send(json.dumps({"op": "init", "encoded_public_key": encoded_public_key}))
                    msg = json.loads(await ws.recv())
                    decrypted_nonce = _decrypt(msg["encrypted_nonce"])
                    proof = base64.urlsafe_b64encode(hashlib.sha256(decrypted_nonce).digest()).rstrip(b"=").decode()
                    await ws.send(json.dumps({"op": "nonce_proof", "proof": proof}))
                    msg = json.loads(await ws.recv())
                    fingerprint = msg["fingerprint"]
                    qr_url = f"https://discordapp.com/ra/{fingerprint}"
                    qr_img = qrcode.make(qr_url)
                    buf = io.BytesIO()
                    qr_img.save(buf, format="PNG")
                    buf.seek(0)
                    await interaction.followup.send(
                        content=f"## {EMOJIS['phone']} Quét mã QR để đăng nhập\n**Mở Discord App** → Ảnh đại diện → **Quét mã QR**\nSau khi quét, nhấn **Xác nhận** trên app.\n-# Mã QR có hiệu lực trong **120 giây**.",
                        file=discord.File(buf, filename="discord_qr.png"), ephemeral=True)

                    token = None
                    async for raw in ws:
                        msg = json.loads(raw)
                        op = msg.get("op")
                        if op == "pending_ticket":
                            try:
                                payload = _decrypt(msg["encrypted_user_payload"]).decode()
                                parts = payload.split(":")
                                if len(parts) >= 4:
                                    uname = parts[3]
                                    disc = parts[1]
                                    tag = uname if disc == "0" else f"{uname}#{disc}"
                                    await interaction.followup.send(
                                        view=_simple_panel(
                                            f"{EMOJIS['green_check']} Đã quét QR thành công!",
                                            f"Tài khoản: **{tag}**\nVui lòng mở Discord App và **nhấn Xác nhận** để hoàn tất.",
                                            discord.Color.green()
                                        ),
                                        ephemeral=True
                                    )
                            except Exception as e:
                                logger.error(f"[QR] Lỗi giải mã pending_ticket: {type(e).__name__}: {e}")
                                try:
                                    await interaction.followup.send(
                                        view=_simple_panel(
                                            f"{EMOJIS['warning']} Lỗi xử lý QR",
                                            f"Đã quét mã nhưng bot không giải mã được dữ liệu.\nLỗi: `{e}`\nVui lòng thử lại.",
                                            discord.Color.orange()
                                        ),
                                        ephemeral=True
                                    )
                                except Exception:
                                    pass
                        elif op == "pending_login":
                            direct_enc = msg.get("encrypted_token")
                            if direct_enc:
                                token = _decrypt(direct_enc).decode()
                                break
                            ticket = msg.get("ticket", "")
                            logger.info(f"[QR Auth] pending_login ticket={ticket[:30]}...")
                            qr_fp = ""
                            try:
                                qr_fp = await asyncio.wait_for(asyncio.shield(warmup_task), timeout=2.0)
                            except Exception:
                                pass
                            status, data = await _exchange_ticket(
                                ticket,
                                user_agent=QR_DEFAULT_UA,
                                session=qr_http_sess,
                                fingerprint=qr_fp,
                            )
                            logger.info(f"[QR Auth] login status={status}")
                            if status == 400 and data.get("captcha_key") == ["captcha-required"]:
                                sitekey = data.get("captcha_sitekey", "")
                                rqdata = data.get("captcha_rqdata", "")
                                rqtoken = data.get("captcha_rqtoken", "")
                                cap_session_id = data.get("captcha_session_id", "")
                                if not NONECAP_API_KEY:
                                    await interaction.followup.send(view=_simple_panel(f"{EMOJIS['locked']} Cần CAPTCHA", "Hệ thống cần xác minh captcha lần này. Vui lòng thử lại sau.", discord.Color.orange()), ephemeral=True)
                                    return
                                await interaction.followup.send(view=_simple_panel(f"{EMOJIS['robot']} Đang giải captcha...", "Đang xử lý (5–30 giây)...", discord.Color.blurple()), ephemeral=True)
                                captcha_token, solved_ua, solve_id = await _solve_hcaptcha(
                                    sitekey, rqdata, rqtoken, url="https://discord.com/login", user_agent=QR_DEFAULT_UA
                                )
                                if not captcha_token:
                                    await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Captcha thất bại", "Không giải được captcha. Vui lòng thử lại sau.", discord.Color.red()), ephemeral=True)
                                    return
                                status, data = await _exchange_ticket(
                                    ticket,
                                    captcha_token,
                                    captcha_rqtoken=rqtoken,
                                    captcha_session_id=cap_session_id,
                                    user_agent=solved_ua or QR_DEFAULT_UA,
                                    session=qr_http_sess,
                                    fingerprint=qr_fp,
                                )
                                logger.info(f"[QR Auth] captcha retry status={status}")
                                if status == 400 and data.get("captcha_key") == ["captcha-required"]:
                                    await _report_nonecap_feedback(solve_id, "rejected", "discord-qr-captcha-rejected")
                            enc_token = data.get("encrypted_token")
                            if not enc_token:
                                err_msg = data.get("message", str(data))
                                if status == 404 and "ticket" in str(err_msg).lower():
                                    await interaction.followup.send(
                                        view=_simple_panel(
                                            f"{EMOJIS['warning']} Phiên QR đã hết hạn",
                                            "Ticket xác nhận QR chỉ có hiệu lực ngắn và đã hết hạn trong lúc giải captcha.\nVui lòng nhấn **Auto Quest bằng QR** và quét lại mã mới.",
                                            discord.Color.orange(),
                                        ),
                                        ephemeral=True,
                                    )
                                else:
                                    await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi QR", f"API {status}: {err_msg}", discord.Color.red()), ephemeral=True)
                                return
                            token = _decrypt(enc_token).decode()
                            break
                        elif op == "cancel":
                            await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Đã hủy", "Bạn đã hủy đăng nhập QR.", discord.Color.orange()), ephemeral=True)
                            return
                    if not token:
                        await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Hết hạn", "Mã QR đã hết hạn. Vui lòng thử lại.", discord.Color.red()), ephemeral=True)
                        return
                    _pending_tokens[uid] = token
                    await interaction.followup.send(view=TermsView(), ephemeral=True, wait=True)
                finally:
                    hb.cancel()
                    if not warmup_task.done():
                        warmup_task.cancel()
    except Exception as e:
        logger.error(f"[QR Auth] Lỗi: {e}")
        try:
            await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi QR", f"```{e}```", discord.Color.red()), ephemeral=True)
        except Exception: pass

# ── Panel View ──────────────────────────────────────────────────────────────
class PanelContainer(discord.ui.Container):
    _gif = discord.ui.MediaGallery(discord.MediaGalleryItem(discord.UnfurledMediaItem("https://i.giphy.com/TiPCO8vJ8INyJ9x69c.webp")))
    _title = _text(
        "## " + " ".join(
            part for part in (
                EMOJIS.get("panel_title_left", ""),
                "QUEST AUTO-COMPLETER",
                EMOJIS.get("panel_title_right", ""),
            ) if part
        )
    )
    _desc = _text("Token chỉ dùng để hoàn thành quest, không lưu trữ.")
    _sep3 = _sep()
    _row = discord.ui.ActionRow()
    _sep4 = _sep()
    _footer = _text("-# By: 𝕮𝖆̣̂𝖚 𝕺̂𝖓𝖌 𝕿𝖗𝖔̛̀𝖎 🐸 • Quest Auto-Completer")

    def __init__(self):
        super().__init__()

    @_row.button(label="Auto Quest", style=discord.ButtonStyle.primary, emoji=EMOJIS['gamepad'], custom_id="coc:auto_quest")
    async def auto_quest(self, interaction: discord.Interaction, button: Button):
        try:
            await interaction.response.send_message(view=MethodSelectView(), ephemeral=True)
        except discord.errors.HTTPException as e:
            if e.status == 429:
                logger.warning(f"[Panel] 429 rate limit khi gửi MethodSelectView, thử followup sau 2s...")
                await asyncio.sleep(2)
                try:
                    await interaction.followup.send(view=MethodSelectView(), ephemeral=True)
                except Exception:
                    pass
            else:
                raise

    @_row.button(label="Status", style=discord.ButtonStyle.secondary, emoji=EMOJIS['chart'], custom_id="coc:status")
    async def status(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            uid = interaction.user.id
            session = active_sessions.get(uid)
            if not session or not session.running:
                await interaction.followup.send(view=_simple_panel(f"{EMOJIS['chart']} Trạng thái", "Bạn không có phiên quest nào đang chạy.", discord.Color.blurple()), ephemeral=True)
                return
            elapsed = int((dt.datetime.now() - session.start_time).total_seconds())
            mins, secs = divmod(elapsed, 60)
            done = sum(1 for r in session.results if r.outcome == "COMPLETED")
            failed = sum(1 for r in session.results if r.outcome == "FAILED")
            total = len(session.all_infos)
            await interaction.followup.send(view=_simple_panel(
                f"{EMOJIS['chart']} Trạng thái phiên hiện tại",
                f"**Người dùng:** `{session.username or interaction.user.display_name}`\n"
                f"**Thời gian chạy:** `{mins}m {secs}s`\n"
                f"**Tổng quest:** `{total}`\n"
                f"**Hoàn thành:** `{done}`\n"
                f"**Thất bại:** `{failed}`\n\n"
                f"*Nhấn Stop Quest để dừng*",
                discord.Color.blurple()
            ), ephemeral=True)
        except Exception as e:
            await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(e), discord.Color.red()), ephemeral=True)

    @_row.button(label="Stop Quest", style=discord.ButtonStyle.danger, emoji=EMOJIS['stop'], custom_id="coc:stop_quest")
    async def stop_quest(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            uid = interaction.user.id
            session = active_sessions.get(uid)
            if not session or not session.running:
                await interaction.followup.send(view=_simple_panel(f"{EMOJIS['warning']} Không có phiên", "Bạn không có phiên quest nào đang chạy.", discord.Color.orange()), ephemeral=True)
                return
            discord_user = session.discord_user or interaction.user
            all_infos = list(getattr(session, "all_infos", []))
            results = list(session.results)
            guild_id = session.guild_id

            session.stop()
            active_sessions.pop(uid, None)
            for m in getattr(session, "dm_messages", []):
                if m:
                    try: await m.delete()
                    except Exception: pass

            await interaction.followup.send(view=_simple_panel(f"{EMOJIS['stop']} Đã dừng Quest", f"Phiên quest của **{discord_user.display_name}** đã được dừng.\nKiểm tra **DM** để xem tổng kết.", discord.Color.orange()), ephemeral=True)
            try:
                await discord_user.send(view=_simple_panel(f"{EMOJIS['stop']} Đã dừng", "Phiên quest đã dừng giữa chừng.", discord.Color.orange()))
            except Exception: pass
            await send_log(guild_id, discord_user, all_infos, results, stopped=True)
        except Exception as e:
            logger.error(f"[stop btn] {e}")
            try:
                await interaction.followup.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi", str(e), discord.Color.red()), ephemeral=True)
            except Exception: pass

class PanelView(discord.ui.LayoutView):
    panel = PanelContainer()
    def __init__(self):
        super().__init__(timeout=None)

# ── Quest Session runner ─────────────────────────────────────────────────────
async def run_quest_session(session: QuestSession, user: discord.User):
    all_infos: list[QuestInfo] = []
    results: list[QuestResult] = []
    msg1 = msg2 = msg3 = None
    last_edit: float = 0
    progress: dict = {}
    lock = asyncio.Lock()
    msg3_created = False

    session.discord_user = user
    session.dm_messages = []

    try:
        msg1 = await user.send(view=_simple_panel(f"{EMOJIS['load']} Đang quét nhiệm vụ...", "Xin chào! Đang kết nối và quét danh sách quest...\n⏱️ Vui lòng chờ trong giây lát.", discord.Color.blurple()))
        session.dm_messages = [msg1]
    except Exception: pass

    async def safe_edit3():
        nonlocal last_edit
        if msg3 is None or lock.locked(): return
        async with lock:
            now = asyncio.get_event_loop().time()
            gap = now - last_edit
            if gap < 2.0:
                await asyncio.sleep(2.0 - gap)
            try:
                await msg3.edit(view=build_progress_v2(user, progress, results))
                last_edit = asyncio.get_event_loop().time()
            except Exception: pass

    async def on_quests_found(infos):
        nonlocal msg2, all_infos
        all_infos = infos
        session.all_infos = infos
        await asyncio.sleep(2)
        try:
            msg2 = await user.send(view=build_questlist_v2(user, infos))
            session.dm_messages = [msg1, msg2]
        except Exception: pass

    async def on_quest_start(qi):
        nonlocal msg3, last_edit, msg3_created
        progress[str(qi.id)] = {"qi": qi, "pct": 0, "done": False}
        if not msg3_created:
            msg3_created = True
            await asyncio.sleep(2)
            try:
                msg3 = await user.send(view=build_progress_v2(user, progress, results))
                last_edit = asyncio.get_event_loop().time()
                session.dm_messages = [msg1, msg2, msg3]
            except Exception: pass
        else:
            await safe_edit3()

    async def on_quest_progress(qi, pct):
        if str(qi.id) in progress:
            progress[str(qi.id)]["pct"] = pct
        session.results = list(results)
        await safe_edit3()

    async def on_quest_done(qi, result):
        results.append(result)
        if str(qi.id) in progress:
            progress[str(qi.id)]["pct"] = 100
            progress[str(qi.id)]["done"] = True
        session.results = list(results)
        await safe_edit3()

    async def on_all_done(infos, final_results):
        record_history(user, final_results, infos)
        for m in [msg1, msg2, msg3]:
            if m:
                try: await m.delete()
                except Exception: pass
        try:
            await user.send(view=build_final_v2(user, infos, final_results))
        except Exception: pass
        await send_log(session.guild_id, user, infos, final_results, stopped=False)

    try:
        await session.run_once(
            on_quests_found=on_quests_found,
            on_quest_start=on_quest_start,
            on_quest_progress=on_quest_progress,
            on_quest_done=on_quest_done,
            on_all_done=on_all_done,
        )
    except asyncio.CancelledError:
        pass
    except Exception as ex:
        try:
            await user.send(view=_simple_panel(f"{EMOJIS['red_cross']} Lỗi xảy ra", str(ex), discord.Color.red()))
        except Exception: pass
    finally:
        active_sessions.pop(user.id, None)
        session.close()

def record_history(user: discord.User, results: list, all_infos: list):
    uid = str(user.id)
    if uid not in quest_history: quest_history[uid] = []
    completed = [r.info.name for r in results if r.outcome == "COMPLETED"]
    failed = [r.info.name for r in results if r.outcome == "FAILED"]
    quest_history[uid].insert(0, {
        "timestamp": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "username": user.display_name,
        "total_quests": len(all_infos),
        "completed": completed,
        "failed": failed,
    })
    quest_history[uid] = quest_history[uid][:20]
    save_history()

def build_progress_v2(user: discord.User, progress: dict, results: list) -> discord.ui.LayoutView:
    done_n = sum(1 for r in results if r.outcome == "COMPLETED")
    lines = []
    for _id, info in progress.items():
        qi, pct, done = info["qi"], info["pct"], info["done"]
        icon = EMOJIS["blacktick"] if done else EMOJIS["loading"]
        lines.append(f"{icon} **{qi.name}**\n╰ `{make_bar(pct)}` **{pct}%** • `{qi.duration_str}`")
    return _layout(discord.ui.Container(
        discord.ui.Section(
            _text(f"## {EMOJIS['load']} Đang hoàn thành Quest...\n <a:chartincreasing8h:1535379771079270460> **Tiến độ** • Đã xong: **{done_n}/{len(progress)}**"),
            accessory=discord.ui.Thumbnail(user.display_avatar.url),
        ),
        _sep(),
        _text("\n".join(lines) or "*Đang khởi động...*"),
        _sep(),
        _text("*Cậu Ông Trời • Đang xử lý...*"),
    ))

def build_questlist_v2(user: discord.User, infos: list) -> discord.ui.LayoutView:
    total = len(infos)
    done = sum(1 for q in infos if q.completed)
    needs = sum(1 for q in infos if q.needs_action)
    exp = sum(1 for q in infos if q.is_expired)
    lines = []
    for qi in infos:
        name = qi.name.strip()
        lines.append(f"{qi.status_emoji} **{name}**\n╰ `{qi.task_type}` • `{qi.duration_str}` • {qi.status_text}")
    summary = f"Tìm thấy **{total}** quest: {EMOJIS['green_check']} **{done}** xong • {EMOJIS['kinhngh']} **{needs}** cần làm • {EMOJIS['errorX']} **{exp}** hết hạn"
    body = "\n".join(lines)
    if len(summary + body) > 3800:
        body = body[:3800 - len(summary)].rsplit("\n", 1)[0] + "\n*...và thêm*"
    return _layout(discord.ui.Container(
        discord.ui.Section(_text(f"## {EMOJIS['clipboard']} Danh sách Quest\n{summary}"), accessory=discord.ui.Thumbnail(user.display_avatar.url)),
        _sep(),
        _text(body),
        _sep(),
        _text("*Cậu Ông Trời • Đang xử lý...*"),
    ))

def build_final_v2(user: discord.User, all_infos: list, results: list) -> discord.ui.LayoutView:
    total = len(all_infos)
    done_bef = sum(1 for q in all_infos if q.completed)
    exp = sum(1 for q in all_infos if q.is_expired)
    now_done = sum(1 for r in results if r.outcome == "COMPLETED")
    total_d = done_bef + now_done
    summary = f"Xin chào **{user.display_name}**, tất cả quest đã hoàn thành từ trước!" if not results else f"Xin chào **{user.display_name}**, đã xử lý **{now_done}/{len(results)}** quest thành công!"
    warn_line = f"\n{EMOJIS['warning']} **{exp}** quest hết hạn/không hỗ trợ" if exp else ""
    stats = f"```\nTổng quest:    {total}\nĐã xong:       {total_d}\nPhiên này:     +{now_done}\nHết hạn:       {exp}\n```"
    return _layout(discord.ui.Container(
        discord.ui.Section(_text(f"## {EMOJIS['baove']} BÁO CÁO TỔNG KẾT CHI TIẾT\n{summary}\n\n{EMOJIS['green_check']} **{total_d}/{total}** quest đã xong{warn_line}"),
                           accessory=discord.ui.Thumbnail(user.display_avatar.url)),
        _sep(),
        _text(f"{EMOJIS['magnifier']} **Kết quả quét**\n{stats}"),
        _sep(),
        _text(f"{EMOJIS['locked']} **Bảo mật**\nToken của bạn đã được **xóa hoàn toàn** khỏi hệ thống."),
        _sep(),
        _text("*Quest Auto-Completer • By: 𝕮𝖆̣̂𝖚 𝕺̂𝖓𝖌 𝕿𝖗𝖔̛̀𝖎 🐸!*"),
    ))

def make_bar(pct: int, w: int = 12) -> str:
    f = int(pct / 100 * w)
    return "▓" * f + "░" * (w - f)

async def send_log(guild_id: Optional[int], user: discord.User, all_infos: list, results: list, stopped: bool = False):
    if not guild_id: return
    gcfg = guild_config.get(str(guild_id), {})
    log_ch_id = gcfg.get("log_channel")
    if not log_ch_id: return
    ch = bot.get_channel(log_ch_id)
    if not ch or not isinstance(ch, discord.TextChannel): return
    try:
        await ch.send(view=build_log_v2(user, results, all_infos, stopped=stopped))
    except Exception: pass

def build_log_v2(user: discord.User, results: list, all_infos: list, stopped: bool = False) -> discord.ui.LayoutView:
    now = dt.datetime.now().strftime("%H:%M")
    comp = [r for r in results if r.outcome == "COMPLETED"]
    fail = [r for r in results if r.outcome == "FAILED"]
    pending_total = sum(1 for q in all_infos if not q.completed)
    done_before = sum(1 for q in all_infos if q.completed)
    grand_done = done_before + len(comp)
    grand_total = len(all_infos)

    if stopped:
        title = f"## {EMOJIS['stop']} {user.display_name} — Đã dừng giữa chừng\n**{len(comp)}/{pending_total}** quest hoàn thành trong phiên này"
        colour = 0xFFA500
        body = "\n".join(f"{EMOJIS['green_check']} {r.info.name}" for r in comp)
        body = body if body else "*Chưa hoàn thành quest nào trước khi dừng*"
    elif not results:
        title = f"## {EMOJIS['green_check']} {user.display_name} — Không có quest cần làm\n**{grand_done}/{grand_total}** quest đã hoàn thành từ trước"
        colour = 0x5865F2
        body = "*Tất cả quest đã được xử lý từ trước.*"
    else:
        title = f"## {EMOJIS['rewards']} {user.display_name} — Hoàn thành!\n{EMOJIS['cupgold']} **{len(comp)}/{len(results)}** quest thành công • Tổng: **{grand_done}/{grand_total}**"
        colour = 0x00FF88
        lines = [f"{EMOJIS['green_check']} {r.info.name}" for r in comp]
        lines += [f"{EMOJIS['red_cross']} {r.info.name}" for r in fail]
        body = "\n".join(lines) if lines else "*Chưa xử lý quest nào trong phiên này*"

    return _layout(discord.ui.Container(
        discord.ui.Section(_text(title), accessory=discord.ui.Thumbnail(user.display_avatar.url)),
        _sep(),
        _text(body),
        _sep(),
        _text(f"*User ID: {user.id} • Quest Auto-Completer • {now}*"),
    ))

# ─────────────────────────────────────────────────────────────────────────────
#  CHẠY BOT
# ─────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if not BOT_TOKEN:
        print("❌ Thiếu DISCORD_BOT_TOKEN trong .env!")
    else:
        print("""
╔════════════════════════════════════════╗
║   Quest Auto-Completer (COC)          ║
║   Token + QR login • Quest automation ║
║   Emoji tùy chỉnh trong emojis.py     ║
╚════════════════════════════════════════╝
""")
        bot.run(BOT_TOKEN)
