from __future__ import annotations

import asyncio
import getpass
import hashlib
import time
import html
import json
import logging
import re
import sys
import zipfile
import webbrowser
from datetime import datetime, timezone, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
import builtins

LANGUAGE = "en"
RESTORE_CONFIRMATION = "DELETE AND RESTORE" if LANGUAGE == "en" else "SIL VE YUKLE"
RESUME_COMMAND = "RESUME" if LANGUAGE == "en" else "DEVAM"
NEW_COMMAND = "NEW" if LANGUAGE == "en" else "YENI"
_TRANSLATIONS: dict[str, str] = {}
if LANGUAGE == "en":
    try:
        _TRANSLATIONS = json.loads(Path(__file__).with_name("translations_en.json").read_text(encoding="utf-8"))
    except Exception:
        _TRANSLATIONS = {}


def localize_text(value: Any) -> str:
    text = str(value)
    if LANGUAGE == "en":
        for source_text in sorted(_TRANSLATIONS, key=len, reverse=True):
            text = text.replace(source_text, _TRANSLATIONS[source_text])
    return text


def print(*values: Any, **kwargs: Any) -> None:
    builtins.print(*(localize_text(value) if isinstance(value, str) else value for value in values), **kwargs)


class LocalizedWarnings(list):
    def append(self, item: Any) -> None:
        super().append(localize_text(item))

import aiohttp
import discord
from discord import http as discord_http
from PIL import Image

FORMAT_VERSION = 5
APP_VERSION = "12.1.7-rc1-fix3"
AUDIT_REASON = "Server structure restored from a local backup"
# Ask discord.py to raise on long per-route waits instead of sleeping for days.
# The restore journal records accepted role creations and resumes after the bucket resets.
# The server-provided reset window is persisted; no guessed delay is used.
MAX_RATELIMIT_TIMEOUT_SECONDS: float | None = 60.0


def install_discord_py_rate_limit_guard(rate_limit_class: Any) -> None:
    """Work around discord.py 2.7.1's long-window pre-emptive RateLimited bug.

    In 2.7.1, Ratelimit.acquire checks expires - now against
    _max_ratelimit_timeout BEFORE checking whether tokens remain. A bucket can
    report Remaining=249 and Reset-After=691 seconds, yet the next request is
    rejected without being sent. Temporarily suppress only that pre-check while
    the bucket still has tokens. When remaining <= 0, the configured safety
    ceiling remains active. The HTTP client's separate 429 handling is unchanged.
    """
    original_acquire = getattr(rate_limit_class, "acquire", None)
    if not callable(original_acquire):
        raise RuntimeError(
            "Unsupported discord.py rate-limit implementation: Ratelimit.acquire was not found. "
            "The project pins discord.py==2.7.1."
        )
    if getattr(original_acquire, "_bychester_remaining_guard", False):
        return

    async def acquire_remaining_aware(self: Any) -> None:
        max_timeout = getattr(self, "_max_ratelimit_timeout", None)
        remaining = int(getattr(self, "remaining", 0) or 0)
        if max_timeout is not None and remaining > 0:
            # acquire() has no suspension point on the remaining>0 path in
            # discord.py 2.7.1, so restoring this field immediately is safe.
            self._max_ratelimit_timeout = None
            try:
                await original_acquire(self)
            finally:
                self._max_ratelimit_timeout = max_timeout
            return
        await original_acquire(self)

    acquire_remaining_aware._bychester_remaining_guard = True  # type: ignore[attr-defined]
    rate_limit_class.acquire = acquire_remaining_aware

install_discord_py_rate_limit_guard(discord_http.Ratelimit)


def configure_logging() -> Path:
    """Write Discord HTTP/rate-limit diagnostics to a local log without exposing the bot token."""
    from logging.handlers import RotatingFileHandler

    log_path = Path.cwd() / "discord_api_debug.log"
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_path, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    root.addHandler(console)
    root.addHandler(file_handler)
    logging.getLogger("discord").setLevel(logging.DEBUG)
    logging.getLogger("discord.http").setLevel(logging.DEBUG)
    return log_path


def build_http_trace() -> aiohttp.TraceConfig:
    """Capture rate-limit response headers without logging authorization data."""
    trace = aiohttp.TraceConfig()

    async def on_request_end(session: aiohttp.ClientSession, trace_ctx: Any, params: Any) -> None:
        response = params.response
        path = getattr(response.url, "path", "")
        if response.status != 429 and not (path.endswith("/roles") and params.method in {"POST", "PATCH", "DELETE"}):
            return

        headers = response.headers
        interesting = (
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset-After",
            "X-RateLimit-Bucket",
            "X-RateLimit-Scope",
            "X-RateLimit-Global",
            "Retry-After",
        )
        details = " ".join(f"{name}={headers.get(name, '-')!r}" for name in interesting)
        await asyncio.to_thread(
            logging.getLogger("discord.rate_limit_trace").warning,
            "REST %s %s -> %s; %s", params.method, path, response.status, details
        )

        # Persist only the role-create route's own bucket. A 200 with Remaining=0
        # means this role was accepted, but the next POST may have to wait.
        match = re.fullmatch(r"/api/v\d+/guilds/(\d+)/roles", path)
        if match and params.method == "POST":
            guild_id = match.group(1)
            try:
                remaining = int(headers.get("X-RateLimit-Remaining", "-1"))
            except (TypeError, ValueError):
                remaining = -1
            try:
                reset_after = float(headers.get("X-RateLimit-Reset-After", headers.get("Retry-After", "0")))
            except (TypeError, ValueError):
                reset_after = 0.0
            if response.status == 429:
                remaining = 0
            state = {
                "guild_id": guild_id,
                "method": "POST",
                "status": int(response.status),
                "remaining": remaining,
                "limit": headers.get("X-RateLimit-Limit"),
                "reset_after": reset_after,
                "reset_at_epoch": time.time() + max(0.0, reset_after),
                "bucket": headers.get("X-RateLimit-Bucket"),
                "scope": headers.get("X-RateLimit-Scope"),
                "global": headers.get("X-RateLimit-Global"),
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "source": "live_response",
            }
            if remaining >= 0 or response.status == 429:
                ROLE_RATE_LIMIT_STATE[guild_id] = state
                try:
                    await asyncio.to_thread(_persist_rate_state_sync, guild_id, state)
                except OSError:
                    logging.getLogger("discord.rate_limit_trace").exception(
                        "Could not persist role rate-limit state for guild %s", guild_id
                    )

    trace.on_request_end.append(on_request_end)
    return trace


def enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


def serialize_emoji_reference(emoji: Any) -> dict[str, Any] | None:
    """Store a forum/tag emoji without relying on source-guild emoji IDs at restore time."""
    if emoji is None:
        return None
    emoji_id = getattr(emoji, "id", None)
    if emoji_id is not None:
        return {
            "id": str(emoji_id),
            "name": getattr(emoji, "name", None),
            "animated": bool(getattr(emoji, "animated", False)),
        }
    value = str(emoji)
    return {"unicode": value} if value else None


def resolve_emoji_reference(
    row: dict[str, Any] | None,
    emoji_map: dict[str, discord.Emoji],
    warnings: list[str],
    label: str,
) -> Any | None:
    if not row:
        return None
    if row.get("unicode"):
        return str(row["unicode"])
    if row.get("id"):
        target_emoji = emoji_map.get(str(row["id"]))
        if target_emoji is None:
            warnings.append(f"{label}: özel emoji hedef sunucuda oluşturulamadı; emoji ayarı atlandı.")
            return None
        return discord.PartialEmoji(
            name=target_emoji.name,
            id=target_emoji.id,
            animated=target_emoji.animated,
        )
    return None


async def console_input(prompt: str) -> str:
    # Keep the Discord gateway heartbeat alive while waiting for keyboard input.
    return await asyncio.to_thread(input, localize_text(prompt))


async def await_with_progress(awaitable: Any, label: str, interval: float = 15.0) -> Any:
    """Await a Discord operation while periodically reporting that it is still pending."""
    task = asyncio.ensure_future(awaitable)
    loop = asyncio.get_running_loop()
    started = loop.time()
    while not task.done():
        done, _ = await asyncio.wait({task}, timeout=interval)
        if not done:
            elapsed = int(loop.time() - started)
            # Console writes can block on Windows terminals (for example, when
            # QuickEdit/selection pauses output). Never let stdout stall the
            # asyncio loop: the Discord gateway heartbeat must keep running.
            line = (
                f"    ... {label} pending ({elapsed}s); "
                "waiting for a Discord rate-limit window or API/network response."
                if LANGUAGE == "en" else
                f"    ... {label} beklemede ({elapsed} sn); "
                "Discord rate-limit veya API/ağ yanıtı bekleniyor olabilir."
            )
            await asyncio.to_thread(print, line, flush=True)
    return await task


async def progress_item(index: int, total: int, label: str, every: int = 5) -> None:
    if total and (index == 1 or index % every == 0 or index == total):
        await asyncio.to_thread(print, f"  [{index}/{total}] {label}", flush=True)


def safe_filename(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return value.strip("._") or "discord_server"


async def read_asset(asset: Any, label: str, assets: dict[str, bytes], warnings: list[str]) -> str | None:
    if asset is None:
        return None
    try:
        animated_check = getattr(asset, "is_animated", None)
        animated = bool(animated_check()) if callable(animated_check) else False
        if animated:
            formatter = getattr(asset, "with_format", None)
            download_asset = formatter("gif") if callable(formatter) else asset
            fmt = "gif"
        else:
            formatter = getattr(asset, "with_static_format", None)
            download_asset = formatter("png") if callable(formatter) else asset
            fmt = "png"
        raw = await download_asset.read()
        if not raw:
            raise ValueError("Asset download returned empty data")
        path = f"assets/{label}.{fmt}"
        assets[path] = raw
        return path
    except Exception as exc:
        warnings.append(f"{label} dosyası yedeklenemedi: {type(exc).__name__}: {exc}")
        return None


async def read_asset_with_fallback(
    primary_asset: Any, fallback_asset: Any, label: str, assets: dict[str, bytes], warnings: list[str]
) -> str | None:
    """Read a REST-fetched asset, falling back to the gateway-cached Guild asset."""
    candidates: list[Any] = []
    seen: set[str] = set()
    for asset in (primary_asset, fallback_asset):
        if asset is None:
            continue
        identity = str(getattr(asset, "url", repr(asset)))
        if identity in seen:
            continue
        seen.add(identity)
        candidates.append(asset)

    failures: list[str] = []
    for index, asset in enumerate(candidates):
        attempt_warnings: list[str] = []
        path = await read_asset(asset, label, assets, attempt_warnings)
        if path:
            if index > 0 and failures:
                warnings.append(
                    f"{label}: REST asset read failed; cached guild asset fallback succeeded."
                    if LANGUAGE == "en" else
                    f"{label}: REST görseli okunamadı; önbellekteki sunucu görseli yedek olarak başarıyla alındı."
                )
            return path
        failures.extend(attempt_warnings)

    warnings.extend(failures)
    return None


# Persistent restore safety state. It contains IDs and local paths only; never tokens.
STATE_DIR_NAME = ".restore_state"
ROLE_RATE_LIMIT_STATE: dict[str, dict[str, Any]] = {}


def _state_dir() -> Path:
    path = Path.cwd() / STATE_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _rate_state_file() -> Path:
    return _state_dir() / "role_rate_limits.json"


def _checkpoint_file(target_guild_id: int | str) -> Path:
    return _state_dir() / f"restore_{int(target_guild_id)}.json"


def _load_rate_states() -> dict[str, Any]:
    try:
        value = json.loads(_rate_state_file().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _persist_rate_state_sync(guild_id: str, state: dict[str, Any]) -> None:
    states = _load_rate_states()
    states[str(guild_id)] = state
    _atomic_write_json(_rate_state_file(), states)


def _parse_rate_state_from_log(guild_id: str) -> dict[str, Any] | None:
    """Recover the latest POST-role bucket state from older debug logs."""
    path = Path.cwd() / "discord_api_debug.log"
    if not path.exists():
        return None
    pattern = re.compile(
        rf"^(?P<stamp>\d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}}:\d{{2}}(?:,\d{{3}})?) .*?"
        rf"REST POST /api/v\d+/guilds/{int(guild_id)}/roles -> (?P<status>\d+); .*?"
        rf"X-RateLimit-Remaining='(?P<remaining>\d+)' .*?"
        rf"X-RateLimit-Reset-After='(?P<reset>[0-9.]+)'.*"
    )
    latest: dict[str, Any] | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                match = pattern.search(line)
                if not match:
                    continue
                try:
                    stamp = datetime.strptime(match.group("stamp"), "%Y-%m-%d %H:%M:%S,%f").astimezone()
                    reset_after = float(match.group("reset"))
                    remaining = int(match.group("remaining"))
                    status = int(match.group("status"))
                except (ValueError, OverflowError):
                    continue
                latest = {
                    "guild_id": str(guild_id),
                    "method": "POST",
                    "status": status,
                    "remaining": 0 if status == 429 else remaining,
                    "reset_after": reset_after,
                    "reset_at_epoch": stamp.timestamp() + reset_after,
                    "bucket": "recovered-from-debug-log",
                    "scope": "unknown",
                    "observed_at": stamp.isoformat(),
                    "source": "discord_api_debug.log",
                }
    except OSError:
        return None
    return latest


def get_role_rate_limit_state(guild_id: int | str) -> dict[str, Any] | None:
    key = str(guild_id)
    state = ROLE_RATE_LIMIT_STATE.get(key)
    if state is None:
        state = _load_rate_states().get(key)
    if state is None:
        state = _parse_rate_state_from_log(key)
        if state is not None:
            ROLE_RATE_LIMIT_STATE[key] = state
            try:
                _persist_rate_state_sync(key, state)
            except OSError:
                pass
    return state


def active_role_rate_limit(guild_id: int | str) -> tuple[float, dict[str, Any]] | None:
    state = get_role_rate_limit_state(guild_id)
    if not state:
        return None
    try:
        remaining = int(state.get("remaining", -1))
        reset_at = float(state.get("reset_at_epoch", 0))
    except (TypeError, ValueError):
        return None
    delay = reset_at - time.time()
    if remaining <= 0 and delay > 2:
        return delay, state
    return None


def backup_sha256(path: Path) -> str:
    digest = __import__("hashlib").sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_restore_checkpoint(target_guild_id: int | str) -> dict[str, Any] | None:
    try:
        value = json.loads(_checkpoint_file(target_guild_id).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


async def save_restore_checkpoint(checkpoint: dict[str, Any]) -> None:
    path = _checkpoint_file(checkpoint["target_guild_id"])
    await asyncio.to_thread(_atomic_write_json, path, checkpoint)


def delete_restore_checkpoint(target_guild_id: int | str) -> None:
    try:
        _checkpoint_file(target_guild_id).unlink(missing_ok=True)
    except OSError:
        pass


def role_matches_backup_row(role: discord.Role, row: dict[str, Any]) -> bool:
    try:
        return (
            role.name == str(row.get("name", ""))
            and int(role.permissions.value) == int(row.get("permissions", 0))
            and int(role.colour.value) == int(row.get("colour", 0))
            and bool(role.hoist) == bool(row.get("hoist", False))
            and bool(role.mentionable) == bool(row.get("mentionable", False))
        )
    except (AttributeError, TypeError, ValueError):
        return False


async def detect_legacy_partial_role_restore(
    target: discord.Guild,
    role_rows: list[dict[str, Any]],
    backup_path: Path,
    source_guild_id: str,
) -> dict[str, Any] | None:
    """Detect a pre-checkpoint version that already cleaned channels and created some roles."""
    if not role_rows:
        return None
    try:
        channels = await await_with_progress(target.fetch_channels(), "devam eden kopyayı kontrol etme")
        if channels:
            return None
        roles = await await_with_progress(target.fetch_roles(), "mevcut rolleri kontrol etme")
        me = target.me
        if me is None:
            return None
        bot_member = await await_with_progress(target.fetch_member(me.id), "bot rollerini kontrol etme")
        protected_ids = {role.id for role in bot_member.roles}
        candidates = sorted(
            [r for r in roles if not r.is_default() and not r.managed and r.id not in protected_ids],
            key=lambda r: int(r.id),
        )
        creation_rows = list(reversed(role_rows))
        used: set[int] = set()
        role_map: dict[str, str] = {}
        for row in creation_rows:
            for candidate in candidates:
                if candidate.id in used:
                    continue
                if role_matches_backup_row(candidate, row):
                    used.add(candidate.id)
                    role_map[str(row["id"])] = str(candidate.id)
                    break
        if not role_map or len(used) != len(candidates):
            return None
        return {
            "version": 1,
            "target_guild_id": str(target.id),
            "source_guild_id": str(source_guild_id),
            "backup_path": str(backup_path.resolve()),
            "backup_sha256": backup_sha256(backup_path),
            "target_pre_backup": None,
            "phase": "roles_complete" if len(role_map) == len(role_rows) else "roles",
            "role_map": role_map,
            "known_target_role_ids": [str(r.id) for r in roles],
            "pending_source_role_id": None,
            "pending_before_role_ids": [],
            "legacy_recovered": True,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    except (discord.Forbidden, discord.HTTPException, OSError, ValueError):
        return None


async def reconcile_pending_role(
    target: discord.Guild,
    checkpoint: dict[str, Any],
    row: dict[str, Any],
    role_map: dict[str, discord.Role],
) -> bool:
    """If Discord created a role but the request coroutine was interrupted, map it without POSTing again."""
    source_id = str(row["id"])
    before_ids = {int(x) for x in checkpoint.get("pending_before_role_ids", [])}
    try:
        roles = await await_with_progress(target.fetch_roles(), "bekleyen rolü doğrulama")
    except (discord.Forbidden, discord.HTTPException, discord.RateLimited):
        return False
    me = target.me
    protected_ids: set[int] = set()
    if me is not None:
        try:
            bot_member = await await_with_progress(target.fetch_member(me.id), "bot rollerini doğrulama")
            protected_ids = {r.id for r in bot_member.roles}
        except (discord.Forbidden, discord.HTTPException, discord.RateLimited):
            protected_ids = set()
    matches = [
        role for role in roles
        if role.id not in before_ids
        and role.id not in protected_ids
        and not role.managed
        and not role.is_default()
        and role_matches_backup_row(role, row)
    ]
    if len(matches) != 1:
        return False
    role = matches[0]
    role_map[source_id] = role
    checkpoint.setdefault("role_map", {})[source_id] = str(role.id)
    known = {str(x) for x in checkpoint.get("known_target_role_ids", [])}
    known.add(str(role.id))
    checkpoint["known_target_role_ids"] = sorted(known, key=int)
    checkpoint["pending_source_role_id"] = None
    checkpoint["pending_before_role_ids"] = []
    checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
    await save_restore_checkpoint(checkpoint)
    return True


def first_frame_png(raw: bytes) -> bytes:
    """Convert an image (including an animated GIF) to a Discord-compatible PNG."""
    with Image.open(BytesIO(raw)) as image:
        try:
            image.seek(0)
        except EOFError:
            pass
        frame = image.copy()
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGBA" if "A" in frame.getbands() else "RGB")
        output = BytesIO()
        frame.save(output, format="PNG", optimize=True)
        return output.getvalue()


async def apply_guild_image(
    target: discord.Guild, key: str, raw: bytes, label: str, warnings: list[str]
) -> bool:
    """Upload one guild image without replacing the full cached Guild with a partial response."""
    try:
        await await_with_progress(target.edit(**{key: raw}, reason=AUDIT_REASON), label)
        print(f"  [OK] {label}", flush=True)
        return True
    except Exception as exc:
        warnings.append(f"{label} uygulanamadı: {type(exc).__name__}: {exc}")
        print(f"  [UYARI] {label} uygulanamadı: {type(exc).__name__}: {exc}", flush=True)
        return False


def serialize_overwrites(channel: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    try:
        items = channel.overwrites.items()
    except Exception:
        return result

    for target, overwrite in items:
        allow, deny = overwrite.pair()
        target_type = enum_value(getattr(target, "type", None))
        if isinstance(target, discord.Role) or target_type in (0, "role", "ROLE"):
            kind = "role"
        elif isinstance(target, discord.Member) or target_type in (1, "member", "MEMBER"):
            kind = "member"
        else:
            continue
        result.append({
            "kind": kind,
            "id": str(target.id),
            "name": getattr(target, "name", ""),
            "allow": allow.value,
            "deny": deny.value,
        })
    return result


def serialize_channel(channel: Any) -> dict[str, Any] | None:
    row: dict[str, Any] = {
        "id": str(channel.id),
        "name": channel.name,
        "position": int(getattr(channel, "position", 0)),
        "category_id": str(channel.category_id) if getattr(channel, "category_id", None) else None,
        "overwrites": serialize_overwrites(channel),
    }

    if isinstance(channel, discord.CategoryChannel):
        row["type"] = "category"
        return row

    if isinstance(channel, discord.StageChannel):
        row.update({
            "type": "stage",
            "topic": getattr(channel, "topic", None),
            "bitrate": int(channel.bitrate),
            "user_limit": int(channel.user_limit),
            "rtc_region": getattr(channel, "rtc_region", None),
            "video_quality_mode": enum_value(getattr(channel, "video_quality_mode", None)),
            "nsfw": bool(getattr(channel, "nsfw", False)),
        })
        return row

    if isinstance(channel, discord.VoiceChannel):
        row.update({
            "type": "voice",
            "bitrate": int(channel.bitrate),
            "user_limit": int(channel.user_limit),
            "rtc_region": getattr(channel, "rtc_region", None),
            "video_quality_mode": enum_value(getattr(channel, "video_quality_mode", None)),
            "nsfw": bool(getattr(channel, "nsfw", False)),
        })
        return row

    if isinstance(channel, discord.ForumChannel):
        row.update({
            "type": "media" if channel.is_media() else "forum",
            "topic": getattr(channel, "topic", None),
            "slowmode_delay": int(getattr(channel, "slowmode_delay", 0)),
            "nsfw": bool(getattr(channel, "nsfw", False)),
            "default_auto_archive_duration": int(getattr(channel, "default_auto_archive_duration", 1440)),
            "default_thread_slowmode_delay": int(getattr(channel, "default_thread_slowmode_delay", 0)),
            "default_sort_order": enum_value(getattr(channel, "default_sort_order", None)),
            "default_layout": enum_value(getattr(channel, "default_layout", None)),
            "default_reaction_emoji": serialize_emoji_reference(getattr(channel, "default_reaction_emoji", None)),
            "available_tags": [
                {
                    "name": tag.name,
                    "moderated": bool(tag.moderated),
                    "emoji": serialize_emoji_reference(getattr(tag, "emoji", None)),
                }
                for tag in getattr(channel, "available_tags", [])
            ],
        })
        return row

    if isinstance(channel, discord.TextChannel):
        is_news = False
        try:
            is_news = bool(channel.is_news())
        except Exception:
            pass
        row.update({
            "type": "news" if is_news else "text",
            "topic": channel.topic,
            "slowmode_delay": int(channel.slowmode_delay),
            "nsfw": bool(channel.nsfw),
            "default_auto_archive_duration": int(getattr(channel, "default_auto_archive_duration", 1440)),
            "default_thread_slowmode_delay": int(getattr(channel, "default_thread_slowmode_delay", 0)),
        })
        return row

    return None


def serialize_automod_rule(rule: Any) -> dict[str, Any]:
    trigger = getattr(rule, "trigger", None)
    actions: list[dict[str, Any]] = []
    for action in getattr(rule, "actions", []):
        duration = getattr(action, "duration", None)
        actions.append({
            "type": int(enum_value(getattr(action, "type", 0))),
            "channel_id": str(action.channel_id) if getattr(action, "channel_id", None) else None,
            "duration_seconds": int(duration.total_seconds()) if duration is not None else None,
            "custom_message": getattr(action, "custom_message", None),
        })
    presets = getattr(trigger, "presets", None)
    preset_data = None
    if presets is not None and bool(presets):
        # AutoModPresets is a discord.py flag object, not a list of enum members.
        preset_data = {
            "profanity": bool(getattr(presets, "profanity", False)),
            "sexual_content": bool(getattr(presets, "sexual_content", False)),
            "slurs": bool(getattr(presets, "slurs", False)),
        }
    return {
        "id": str(rule.id),
        "name": rule.name,
        "event_type": int(enum_value(rule.event_type)),
        "trigger_type": int(enum_value(getattr(rule, "trigger_type", getattr(trigger, "type", 1)))),
        "trigger": {
            "keyword_filter": list(getattr(trigger, "keyword_filter", None) or []),
            "regex_patterns": list(getattr(trigger, "regex_patterns", None) or []),
            "allow_list": list(getattr(trigger, "allow_list", None) or []),
            "presets": preset_data,
            "mention_limit": getattr(trigger, "mention_limit", None),
            "mention_raid_protection": getattr(trigger, "mention_raid_protection", None),
        },
        "actions": actions,
        "enabled": bool(rule.enabled),
        "exempt_role_ids": [str(value) for value in getattr(rule, "exempt_role_ids", set())],
        "exempt_channel_ids": [str(value) for value in getattr(rule, "exempt_channel_ids", set())],
    }


def bot_invite_url(bot_row: dict[str, Any], target_guild_id: int | None = None) -> str:
    params: dict[str, str] = {
        "client_id": str(bot_row["id"]),
        "scope": "bot applications.commands",
        "permissions": str(int(bot_row.get("permissions", 0))),
    }
    if target_guild_id is not None:
        params["guild_id"] = str(target_guild_id)
        params["disable_guild_select"] = "true"
    return "https://discord.com/oauth2/authorize?" + urlencode(params)


def bot_setup_text(bots: list[dict[str, Any]], target_guild_id: int | None = None) -> str:
    lines = [
        "DISCORD BOT KURULUM LISTESI",
        "===========================",
        "Bu liste kaynak sunucuda gorulen bot hesaplarini ve resmi Discord OAuth2 davet baglantilarini icerir.",
        "Her bot icin Discord OAuth2 ekraninda ayri ayri onay gerekir; hedef sunucuda Sunucuyu Yonet izni olan hesapla acin.",
        "Public Bot kapaliysa yalnizca uygulama sahibi botu sunucuya ekleyebilir.",
        "Botlarin kendi web panellerindeki ayarlar, log hedefleri ve gizli entegrasyon verileri bu listeyle tasinmaz.",
        "",
    ]
    if not bots:
        lines.append("Kaynak sunucuda tespit edilebilen bot hesabi bulunamadi.")
    for index, bot in enumerate(bots, 1):
        lines.extend([
            f"{index}. {bot.get('name') or 'Bilinmeyen bot'}",
            f"   Kullanici/uygulama ID: {bot['id']}",
            f"   Kaynak sunucudaki rol izin bitmask'i: {bot.get('permissions', 0)}",
            f"   Davet: {bot_invite_url(bot, target_guild_id)}",
            "",
        ])
    lines.extend([
        "MANUEL PANEL KONTROLU",
        "---------------------",
        "Botu hedef sunucuya ekledikten sonra botun kendi dashboard'una girerek log kanallari, moderasyon,",
        "otomatik rol, hos geldin, kayit, ticket ve ozel komut ayarlarini yeniden secin veya botun destekledigi",
        "resmi export/import ozelligini kullanin. Her botun panel verisi yalnizca o botun saglayicisi tarafindan",
        "yetkilendirilen API/export yontemiyle aktarilabilir.",
    ])
    return "\n".join(lines) + "\n"


def bot_setup_html(bots: list[dict[str, Any]], target_guild_id: int | None = None) -> str:
    '''Build a local, clickable installer page; Discord still requires human OAuth approval.'''
    cards: list[str] = []
    for index, bot in enumerate(bots, 1):
        name = html.escape(str(bot.get("name") or bot.get("username") or "Bilinmeyen bot"))
        username = html.escape(str(bot.get("username") or ""))
        bot_id = html.escape(str(bot.get("id", "")))
        permissions = int(bot.get("permissions", 0))
        invite = html.escape(bot_invite_url(bot, target_guild_id), quote=True)
        cards.append(
            f'''<article class="bot"><div class="number">{index:02d}</div>
            <div class="details"><h2>{name}</h2><p>{username} · ID: <code>{bot_id}</code></p>
            <p class="muted">Kaynak sunucuda görülen izin değeri: <code>{permissions}</code></p></div>
            <a class="button" href="{invite}" target="_blank" rel="noopener noreferrer">Discord'a ekle ↗</a></article>'''
        )
    if not cards:
        cards.append('<p class="empty">Yedekte bot kaydı bulunamadı. Kaynak sunucunun yedeklemesi sırasında bot listesi alınamamış olabilir.</p>')
    target_text = f"Hedef sunucu ID: {target_guild_id}" if target_guild_id is not None else "Hedef sunucuyu Discord ekranında seçin."
    target_text = html.escape(target_text)
    body = "\n".join(cards)
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Discord Bot Kurulum Merkezi</title>
<style>
:root{{--bg:#111827;--panel:#1f2937;--text:#f9fafb;--muted:#aab4c4;--accent:#5865f2;--line:#374151}}
*{{box-sizing:border-box}}body{{margin:0;padding:32px 18px;background:var(--bg);color:var(--text);font:15px/1.55 system-ui,Segoe UI,sans-serif}}
main{{max-width:900px;margin:auto}}h1{{font-size:28px;margin:0 0 6px}}.sub,.muted{{color:var(--muted)}}.notice{{margin:22px 0;padding:16px 18px;background:#332b17;border:1px solid #78632e;border-radius:12px}}
.bot{{display:flex;align-items:center;gap:18px;padding:18px;margin:12px 0;background:var(--panel);border:1px solid var(--line);border-radius:14px}}
.number{{font-weight:700;color:#9ca3af;font-size:20px}}.details{{flex:1;min-width:0}}h2{{font-size:17px;margin:0 0 2px}}p{{margin:3px 0;overflow-wrap:anywhere}}code{{color:#d1d5db}}.button{{display:inline-block;white-space:nowrap;padding:10px 14px;background:var(--accent);color:white;text-decoration:none;border-radius:9px;font-weight:650}}
.button:hover{{filter:brightness(1.1)}}.empty{{padding:18px;background:var(--panel);border-radius:12px}}footer{{margin-top:26px;color:var(--muted);font-size:13px}}
@media(max-width:650px){{.bot{{align-items:flex-start;flex-wrap:wrap}}.button{{margin-left:38px}}}}
</style></head><body><main>
<h1>Discord Bot Kurulum Merkezi</h1><p class="sub">{target_text} · {len(bots)} bot kaydı</p>
<div class="notice"><strong>Önemli:</strong> Her bot için aşağıdaki düğmeye basıp Discord OAuth2 ekranında kurulumu ayrıca onaylamalısınız. Bu işlem sunucu sahibi veya <b>Sunucuyu Yönet</b> izni olan bir hesapla yapılmalıdır. Uygulama sahibi botu herkese açık kurulum için etkinleştirmediyse bağlantı çalışmayabilir; bu durumda botun geliştiricisi/uygulama sahibi kurulum izni vermelidir. İzin ekranını her bot için kontrol edin.</div>
{body}
<footer>Bu sayfa bilgisayarınızda yerel olarak oluşturuldu. Botların kendi panellerindeki ticket, log, moderasyon, kayıt ve otomatik rol ayarları bu bağlantılarla aktarılmaz. Bunlar ilgili bot sağlayıcısının export/import veya API desteğiyle taşınabilir.</footer>
</main></body></html>'''


def write_bot_install_center(
    bots: list[dict[str, Any]], target_guild_id: int | None = None, target_name: str = "sunucu"
) -> tuple[Path, Path]:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"BotInstall_{safe_filename(target_name)}_{stamp}" if LANGUAGE == "en" else f"BotKurulum_{safe_filename(target_name)}_{stamp}"
    text_path = Path.cwd() / f"{base}.txt"
    html_path = Path.cwd() / f"{base}.html"
    text_path.write_text(localize_text(bot_setup_text(bots, target_guild_id)), encoding="utf-8")
    html_path.write_text(localize_text(bot_setup_html(bots, target_guild_id)), encoding="utf-8")
    return text_path, html_path


async def capture_welcome_screen(guild: discord.Guild, warnings: list[str]) -> dict[str, Any] | None:
    if "COMMUNITY" not in guild.features:
        return None
    try:
        screen = await guild.welcome_screen()
        return {
            "enabled": bool(screen.enabled),
            "description": screen.description,
            "welcome_channels": [
                {
                    "channel_id": str(item.channel.id),
                    "description": item.description,
                    "emoji": serialize_emoji_reference(item.emoji),
                }
                for item in screen.welcome_channels
            ],
        }
    except Exception as exc:
        warnings.append(f"Hos geldin ekrani yedeklenemedi: {type(exc).__name__}: {exc}")
        return None


async def capture_onboarding(guild: discord.Guild, warnings: list[str]) -> dict[str, Any] | None:
    if "COMMUNITY" not in guild.features:
        return None
    try:
        onboarding = await guild.onboarding()
        prompts = []
        for prompt in onboarding.prompts:
            prompts.append({
                "type": int(enum_value(prompt.type)),
                "title": prompt.title,
                "single_select": bool(prompt.single_select),
                "required": bool(prompt.required),
                "in_onboarding": bool(prompt.in_onboarding),
                "options": [
                    {
                        "title": option.title,
                        "description": option.description,
                        "emoji": serialize_emoji_reference(option.emoji),
                        "channel_ids": [str(value) for value in option.channel_ids],
                        "role_ids": [str(value) for value in option.role_ids],
                    }
                    for option in prompt.options
                ],
            })
        return {
            "enabled": bool(onboarding.enabled),
            "mode": int(enum_value(onboarding.mode)),
            "default_channel_ids": [str(value) for value in onboarding.default_channel_ids],
            "prompts": prompts,
        }
    except Exception as exc:
        warnings.append(f"Onboarding ayarlari yedeklenemedi: {type(exc).__name__}: {exc}")
        return None


async def capture_automod(guild: discord.Guild, warnings: list[str]) -> list[dict[str, Any]]:
    try:
        rules = await guild.fetch_automod_rules()
    except discord.NotFound:
        return []
    except Exception as exc:
        warnings.append(f"AutoMod kurallari okunamadi (Manage Server izni gerekebilir): {type(exc).__name__}: {exc}")
        return []
    return [serialize_automod_rule(rule) for rule in rules]


def source_access_diagnostics(guild: discord.Guild) -> list[str]:
    """Report source-side visibility limits before creating a backup.

    This deliberately does not attempt to bypass Discord permissions. A public
    invite or guild ID is not sufficient to read private server configuration.
    """
    notes: list[str] = []
    me = guild.me
    if me is None:
        notes.append("Botun kaynak sunucudaki üyelik kaydı bulunamadı; kaynak verilerinin tamamı okunamayabilir." if LANGUAGE == "tr" else
                     "The bot's source-guild member record is unavailable; source data may be incomplete.")
        return notes

    hidden = []
    for channel in list(guild.channels):
        try:
            if not channel.permissions_for(me).view_channel:
                hidden.append(getattr(channel, "name", str(channel.id)))
        except Exception:
            hidden.append(getattr(channel, "name", str(channel.id)))
    if hidden:
        sample = ", ".join(hidden[:8])
        suffix = f" (+{len(hidden) - 8})" if len(hidden) > 8 else ""
        notes.append((f"Kaynakta botun göremediği {len(hidden)} kanal/kategori var; bunların içeriği ve izinleri eksik kalabilir: {sample}{suffix}."
                      if LANGUAGE == "tr" else
                      f"The bot cannot view {len(hidden)} source channels/categories; their data and overwrites may be missing: {sample}{suffix}."))

    intents = getattr(getattr(guild, "_state", None), "_intents", None)
    if intents is not None and not bool(getattr(intents, "members", False)):
        notes.append("Server Members Intent kapalı; üye rol atamaları ve bot envanteri eksik kalabilir. Developer Portal'dan açıp botu yeniden başlatın." if LANGUAGE == "tr" else
                     "Server Members Intent is disabled; member-role assignments and bot inventory may be incomplete. Enable it in the Developer Portal and restart the bot.")
    return notes


async def make_backup(
    guild: discord.Guild,
    guild_details: discord.Guild | None = None,
) -> Path:
    """Create a ZIP backup using cached guild collections and optional fresh REST metadata."""
    warnings: list[str] = LocalizedWarnings()
    for diagnostic in source_access_diagnostics(guild):
        warnings.append(diagnostic)
        print("[KAYNAK ERİŞİM UYARISI] " + diagnostic if LANGUAGE == "tr" else "[SOURCE ACCESS WARNING] " + diagnostic)
    assets: dict[str, bytes] = {}
    # Use the cached Guild for roles/channels/member enumeration. fetch_guild()
    # supplies a fresh REST snapshot for server name, features and image assets.
    # When omitted (for example, the safety backup before restore), fall back to guild.
    metadata_guild = guild_details or guild

    # REST metadata is preferred, but some discord.py Guild snapshots omit
    # optional image hashes. Fall back to the Gateway-cached source Guild so
    # the backup does not silently lose a visible icon/banner/splash.
    source_name = getattr(metadata_guild, "name", None) or getattr(guild, "name", "")
    source_description = getattr(metadata_guild, "description", None)
    if source_description is None:
        source_description = getattr(guild, "description", None)
    metadata_features = list(getattr(metadata_guild, "features", None) or [])
    if not metadata_features:
        metadata_features = list(getattr(guild, "features", None) or [])

    guild_data: dict[str, Any] = {
        "id": str(guild.id),
        "name": source_name,
        "description": source_description,
        "community_enabled": "COMMUNITY" in metadata_features,
        "membership_screening_enabled": "MEMBER_VERIFICATION_GATE_ENABLED" in metadata_features,
        "guild_features": metadata_features,
        "nsfw_level": int(enum_value(getattr(guild, "nsfw_level", 0))),
        "mfa_level": int(enum_value(getattr(guild, "mfa_level", 0))),
        "verification_level": int(enum_value(guild.verification_level)),
        "default_notifications": int(enum_value(guild.default_notifications)),
        "explicit_content_filter": int(enum_value(guild.explicit_content_filter)),
        "preferred_locale": str(enum_value(guild.preferred_locale)),
        "afk_timeout": int(guild.afk_timeout),
        "afk_channel_id": str(guild.afk_channel.id) if guild.afk_channel else None,
        "system_channel_id": str(guild.system_channel.id) if guild.system_channel else None,
        "rules_channel_id": str(guild.rules_channel.id) if getattr(guild, "rules_channel", None) else None,
        "public_updates_channel_id": str(guild.public_updates_channel.id) if getattr(guild, "public_updates_channel", None) else None,
        "premium_progress_bar_enabled": bool(getattr(guild, "premium_progress_bar_enabled", False)),
        "widget_enabled": bool(getattr(guild, "widget_enabled", False)),
        "widget_channel_id": str(guild.widget_channel.id) if getattr(guild, "widget_channel", None) else None,
        "discoverable": getattr(guild, "discoverable", None),
        "invites_disabled": getattr(guild, "invites_disabled", None),
        "raid_alerts_disabled": getattr(guild, "raid_alerts_disabled", None),
        "system_channel_flags": int(enum_value(getattr(guild, "system_channel_flags", 0))),
        "safety_alerts_channel_id": str(guild.safety_alerts_channel.id) if getattr(guild, "safety_alerts_channel", None) else None,
        "icon_asset": None,
        "banner_asset": None,
        "splash_asset": None,
        "discovery_splash_asset": None,
        "everyone_permissions": guild.default_role.permissions.value,
    }
    guild_data["icon_asset"] = await read_asset_with_fallback(
        getattr(metadata_guild, "icon", None), getattr(guild, "icon", None), "server_icon", assets, warnings
    )
    guild_data["banner_asset"] = await read_asset_with_fallback(
        getattr(metadata_guild, "banner", None), getattr(guild, "banner", None), "server_banner", assets, warnings
    )
    guild_data["splash_asset"] = await read_asset_with_fallback(
        getattr(metadata_guild, "splash", None), getattr(guild, "splash", None), "server_splash", assets, warnings
    )
    guild_data["discovery_splash_asset"] = await read_asset_with_fallback(
        getattr(metadata_guild, "discovery_splash", None), getattr(guild, "discovery_splash", None),
        "server_discovery_splash", assets, warnings
    )

    roles: list[dict[str, Any]] = []
    skipped_managed_roles: list[str] = []
    # discord.py's native Role ordering is the authoritative hierarchy order.
    # Sorting by (position, id) is WRONG when two roles share a position: Discord
    # resolves ties using the reverse snowflake-ID order. Save an explicit ordinal
    # so the order survives transfer to a server with completely different role IDs.
    restorable_role_order = 0
    for role in sorted(guild.roles):  # bottom -> top, using discord.py hierarchy comparisons
        if role.is_default():
            continue
        if role.managed:
            skipped_managed_roles.append(role.name)
            continue
        role_icon_asset = await read_asset(getattr(role, "icon", None), f"roles/{role.id}", assets, warnings)
        secondary_colour = getattr(role, "secondary_colour", None)
        tertiary_colour = getattr(role, "tertiary_colour", None)
        roles.append({
            "id": str(role.id),
            "name": role.name,
            "permissions": role.permissions.value,
            "colour": role.colour.value,
            "secondary_colour": getattr(secondary_colour, "value", None),
            "tertiary_colour": getattr(tertiary_colour, "value", None),
            "unicode_emoji": getattr(role, "unicode_emoji", None),
            "icon_asset": role_icon_asset,
            "hoist": bool(role.hoist),
            "mentionable": bool(role.mentionable),
            "position": int(role.position),
            "order": restorable_role_order,
        })
        restorable_role_order += 1

    channels: list[dict[str, Any]] = []
    skipped_channels: list[str] = []
    for channel in sorted(guild.channels, key=lambda item: (item.position, item.id)):
        row = serialize_channel(channel)
        if row is None:
            skipped_channels.append(f"{channel.name} ({getattr(channel.type, 'name', channel.type)})")
        else:
            channels.append(row)

    member_roles: list[dict[str, Any]] = []
    bots_by_id: dict[str, dict[str, Any]] = {}
    seen_member_ids: set[int] = set()

    def record_member(member: discord.Member) -> None:
        if member.id in seen_member_ids:
            return
        seen_member_ids.add(member.id)
        assigned = [str(role.id) for role in member.roles if not role.is_default() and not role.managed]
        if assigned:
            member_roles.append({"user_id": str(member.id), "role_ids": assigned, "is_bot": bool(member.bot)})
        # The backup utility itself is already present in both source/target servers;
        # do not ask the operator to reinstall the tool as one of the copied bots.
        if member.bot and not (guild.me is not None and member.id == guild.me.id):
            bots_by_id[str(member.id)] = {
                "id": str(member.id),
                "name": getattr(member, "global_name", None) or member.name,
                "username": member.name,
                "discriminator": getattr(member, "discriminator", "0"),
                "permissions": int(member.guild_permissions.value),
                "managed_role_names": [role.name for role in member.roles if role.managed],
            }

    try:
        async for member in guild.fetch_members(limit=None):
            record_member(member)
    except Exception as exc:
        warnings.append(
            "Üye listesi tam çekilemedi; önbellekte bulunan üyelerle sınırlı bot listesi oluşturulacak. "
            "Developer Portal > Bot > Privileged Gateway Intents > Server Members Intent ayarını açıp "
            f"botu yeniden başlatın. Ayrıntı: {type(exc).__name__}: {exc}"
        )
        # Best-effort fallback: retain any members/bots already delivered by gateway cache.
        for member in list(guild.members):
            record_member(member)

    bots = list(bots_by_id.values())

    bots.sort(key=lambda row: (row.get("name", "").lower(), row["id"]))
    automod_rules = await capture_automod(guild, warnings)
    welcome_screen = await capture_welcome_screen(guild, warnings)
    onboarding = await capture_onboarding(guild, warnings)

    emojis: list[dict[str, Any]] = []
    for emoji in guild.emojis:
        path = await read_asset(emoji.url, f"emojis/{emoji.id}", assets, warnings)
        emojis.append({
            "id": str(emoji.id),
            "name": emoji.name,
            "animated": bool(emoji.animated),
            "available": bool(emoji.available),
            "roles": [str(role.id) for role in emoji.roles],
            "asset": path,
        })

    stickers: list[dict[str, Any]] = []
    try:
        source_stickers = await guild.fetch_stickers()
    except Exception as exc:
        source_stickers = []
        warnings.append(f"Çıkartma listesi alınamadı: {type(exc).__name__}: {exc}")

    for sticker in source_stickers:
        fmt = enum_value(sticker.format)
        # Discord sticker upload supports raster sticker files; Lottie JSON is left out.
        if fmt not in (1, 2, 4):
            warnings.append(f"Lottie/aktarımı desteklenmeyen çıkartma atlandı: {sticker.name}")
            continue
        ext = {1: "png", 2: "png", 4: "gif"}.get(fmt, "png")
        path = f"assets/stickers/{sticker.id}.{ext}"
        try:
            assets[path] = await sticker.url.read()
        except Exception as exc:
            warnings.append(f"Çıkartma indirilemedi ({sticker.name}): {type(exc).__name__}: {exc}")
            path = None
        stickers.append({
            "id": str(sticker.id),
            "name": sticker.name,
            "description": getattr(sticker, "description", None) or "",
            "tags": getattr(sticker, "tags", None) or "😀",
            "format": int(fmt),
            "asset": path,
        })

    manifest = {
        "format_version": FORMAT_VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "source_guild": guild_data,
        "roles": roles,
        "channels": channels,
        "member_roles": member_roles,
        "bots": bots,
        "automod_rules": automod_rules,
        "welcome_screen": welcome_screen,
        "onboarding": onboarding,
        "emojis": emojis,
        "stickers": stickers,
        "warnings": warnings,
        "skipped_managed_roles": skipped_managed_roles,
        "skipped_channels": skipped_channels,
        "scope_note": (
            "Message history, thread objects, webhooks, integrations, scheduled events, temporary incident-lockdown "
            "states and third-party bot dashboard settings are not included. Some server settings (such as MFA "
            "requirements and boost/feature entitlements) require the owner or depend on the destination server. "
            "Discord-managed/integration roles cannot be recreated. User-specific "
            "channel overwrites are recorded by ID and can only be restored when that same user is "
            "also in the destination server. Member role assignments require the same users to have joined "
            "the target server. Role order requires enough editable positions below the bot role."
        ),
    }

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    filename = f"DiscordBackup_{safe_filename(metadata_guild.name)}_{stamp}.zip"
    path = Path.cwd() / filename
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for asset_path, content in assets.items():
            archive.writestr(asset_path, content)
        archive.writestr("BOT_INSTALL_LIST.txt" if LANGUAGE == "en" else "BOT_KURULUM_LISTESI.txt", localize_text(bot_setup_text(bots)).encode("utf-8"))

    print(f"\nYedek oluşturuldu: {path.resolve()}")
    print(f"Roller: {len(roles)} | Kanallar/kategoriler: {len(channels)} | Üye rol kaydı: {len(member_roles)} | Bot: {len(bots)} | AutoMod: {len(automod_rules)} | Emojiler: {len(emojis)} | Çıkartmalar: {len(stickers)}")
    backed_up_images = [
        label for key, label in (("icon_asset", "simge"), ("banner_asset", "banner"), ("splash_asset", "davet splash"), ("discovery_splash_asset", "keşif splash"))
        if guild_data.get(key)
    ]
    print("Sunucu görselleri yedeklendi: " + (", ".join(backed_up_images) if backed_up_images else "Kaynak sunucuda görünür görsel bulunamadı."))
    print("Sunucu güvenlik ayarları, Community/Onboarding ve hoş geldin ekranı da mevcut izinler ölçüsünde kaydedildi.")
    print("Görsel kontrolü: " + ", ".join(f"{key}={guild_data.get(key) or 'yok'}" for key in ("icon_asset", "banner_asset", "splash_asset", "discovery_splash_asset")))
    if warnings or skipped_managed_roles or skipped_channels:
        print("Bazı öğeler atlandı; ayrıntılar ZIP içindeki manifest.json dosyasında.")
    return path


def read_backup(path: Path) -> tuple[dict[str, Any], zipfile.ZipFile]:
    archive = zipfile.ZipFile(path, "r")
    try:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    except Exception:
        archive.close()
        raise ValueError("Yedek ZIP dosyasında okunabilir manifest.json bulunamadı.")
    if manifest.get("format_version") not in (1, 2, 3, 4, FORMAT_VERSION):
        archive.close()
        raise ValueError("Bu yedek dosyasının biçim sürümü desteklenmiyor.")
    return manifest, archive


def get_asset(archive: zipfile.ZipFile, asset_path: str | None) -> bytes | None:
    if not asset_path:
        return None
    try:
        return archive.read(asset_path)
    except KeyError:
        return None


def matching_channel(guild: discord.Guild, data: dict[str, Any], parent: Any) -> Any | None:
    typ = data["type"]
    wanted_parent = parent.id if parent else None
    for channel in guild.channels:
        if channel.name != data["name"]:
            continue
        current_parent = channel.category.id if channel.category else None
        if current_parent != wanted_parent:
            continue
        if typ == "category" and isinstance(channel, discord.CategoryChannel):
            return channel
        if typ in ("text", "news") and isinstance(channel, discord.TextChannel):
            return channel
        if typ == "voice" and isinstance(channel, discord.VoiceChannel) and not isinstance(channel, discord.StageChannel):
            return channel
        if typ == "stage" and isinstance(channel, discord.StageChannel):
            return channel
        if typ in ("forum", "media") and isinstance(channel, discord.ForumChannel):
            try:
                if bool(channel.is_media()) == (typ == "media"):
                    return channel
            except Exception:
                return channel if typ == "forum" else None
    return None


async def build_overwrites(
    guild: discord.Guild,
    rows: list[dict[str, Any]],
    role_map: dict[str, discord.Role],
    source_guild_id: str,
    warnings: list[str],
    member_cache: dict[int, discord.Member | None] | None = None,
) -> dict[Any, discord.PermissionOverwrite]:
    result: dict[Any, discord.PermissionOverwrite] = {}
    for row in rows:
        target = None
        if row["kind"] == "role":
            target = role_map.get(str(row["id"]))
            if target is None and str(row["id"]) == source_guild_id:
                target = guild.default_role
        elif row["kind"] == "member":
            member_id = int(row["id"])
            if member_cache is not None and member_id in member_cache:
                target = member_cache[member_id]
            else:
                target = guild.get_member(member_id)
                if target is None:
                    try:
                        target = await await_with_progress(
                            guild.fetch_member(member_id),
                            f"kanal üye izni için üye {member_id}",
                        )
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                        if member_cache is not None:
                            member_cache[member_id] = None
                        warnings.append(f"Kanal üye izni atlandı; kullanıcı hedef sunucuda bulunamadı: {row.get('name') or row['id']} ({type(exc).__name__})")
                        target = None
                if member_cache is not None:
                    member_cache[member_id] = target
        if target is None:
            if row["kind"] == "role":
                warnings.append(f"Kanal rol izni atlandı; rol eşleştirilemedi: {row.get('name')}")
            continue
        allow = discord.Permissions(int(row["allow"]))
        deny = discord.Permissions(int(row["deny"]))
        result[target] = discord.PermissionOverwrite.from_pair(allow, deny)
    return result


async def clean_target_automod_rules(target: discord.Guild, rules: list[Any], warnings: list[str]) -> int:
    deleted = 0
    for rule in rules:
        try:
            await rule.delete(reason=AUDIT_REASON + " (replace target AutoMod configuration)")
            deleted += 1
        except discord.NotFound:
            deleted += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            warnings.append(f"Eski AutoMod kurali silinemedi ({getattr(rule, 'name', rule.id)}): {type(exc).__name__}: {exc}")
    return deleted


async def restore_automod_rules(
    target: discord.Guild,
    rows: list[dict[str, Any]],
    role_map: dict[str, discord.Role],
    channel_map: dict[str, Any],
    warnings: list[str],
) -> int:
    restored = 0
    print(f"AutoMod kuralları uygulanıyor ({len(rows)} kural)...", flush=True)
    for index, row in enumerate(rows, start=1):
        await progress_item(index, len(rows), f"AutoMod: {row.get('name', '?')}", every=1)
        try:
            trigger_data = row.get("trigger", {})
            trigger_kwargs: dict[str, Any] = {
                "type": discord.AutoModRuleTriggerType(int(row["trigger_type"])),
            }
            for field in ("keyword_filter", "regex_patterns", "allow_list"):
                if field in trigger_data:
                    trigger_kwargs[field] = list(trigger_data.get(field) or [])
            preset_data = trigger_data.get("presets")
            if isinstance(preset_data, dict):
                trigger_kwargs["presets"] = discord.AutoModPresets(
                    profanity=bool(preset_data.get("profanity", False)),
                    sexual_content=bool(preset_data.get("sexual_content", False)),
                    slurs=bool(preset_data.get("slurs", False)),
                )
            elif isinstance(preset_data, list) and preset_data:
                # Backward compatibility for early development ZIPs that stored a bitmask list.
                mask = 0
                for value in preset_data:
                    try:
                        mask |= int(value)
                    except (TypeError, ValueError):
                        continue
                trigger_kwargs["presets"] = discord.AutoModPresets(
                    profanity=bool(mask & 1),
                    sexual_content=bool(mask & 2),
                    slurs=bool(mask & 4),
                )
            if trigger_data.get("mention_limit") is not None:
                trigger_kwargs["mention_limit"] = int(trigger_data["mention_limit"])
            if trigger_data.get("mention_raid_protection") is not None:
                trigger_kwargs["mention_raid_protection"] = bool(trigger_data["mention_raid_protection"])
            trigger = discord.AutoModTrigger(**trigger_kwargs)

            actions: list[discord.AutoModRuleAction] = []
            for action_row in row.get("actions", []):
                action_type = discord.AutoModRuleActionType(int(action_row["type"]))
                if int(enum_value(action_type)) == int(discord.AutoModRuleActionType.send_alert_message.value):
                    source_channel_id = action_row.get("channel_id")
                    mapped_channel = channel_map.get(str(source_channel_id)) if source_channel_id else None
                    if mapped_channel is None:
                        warnings.append(f"AutoMod '{row['name']}': hedefte eslesmeyen uyari kanali nedeniyle bir aksiyon atlandi.")
                        continue
                    actions.append(discord.AutoModRuleAction(channel_id=mapped_channel.id))
                elif int(enum_value(action_type)) == int(discord.AutoModRuleActionType.timeout.value):
                    seconds = int(action_row.get("duration_seconds") or 60)
                    actions.append(discord.AutoModRuleAction(duration=timedelta(seconds=seconds)))
                elif int(enum_value(action_type)) == int(discord.AutoModRuleActionType.block_message.value) and action_row.get("custom_message"):
                    actions.append(discord.AutoModRuleAction(custom_message=str(action_row["custom_message"])))
                else:
                    actions.append(discord.AutoModRuleAction(type=action_type))

            if not actions:
                warnings.append(f"AutoMod kurali atlandi; aktarilabilir aksiyon kalmadi: {row.get('name')}")
                continue

            exempt_roles = [role_map[rid] for rid in row.get("exempt_role_ids", []) if rid in role_map]
            exempt_channels = [channel_map[rid] for rid in row.get("exempt_channel_ids", []) if rid in channel_map]
            missing_roles = [rid for rid in row.get("exempt_role_ids", []) if rid not in role_map]
            missing_channels = [cid for cid in row.get("exempt_channel_ids", []) if cid not in channel_map]
            if missing_roles or missing_channels:
                warnings.append(f"AutoMod '{row['name']}': eslesmeyen muaf rol/kanallar atlandi.")

            await await_with_progress(target.create_automod_rule(
                name=str(row["name"]),
                event_type=discord.AutoModRuleEventType(int(row["event_type"])),
                trigger=trigger,
                actions=actions,
                enabled=bool(row.get("enabled", False)),
                exempt_roles=exempt_roles,
                exempt_channels=exempt_channels,
                reason=AUDIT_REASON,
            ), f"AutoMod kuralı oluşturma: {row['name']}")
            restored += 1
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError, AttributeError) as exc:
            warnings.append(f"AutoMod kurali olusturulamadi ({row.get('name', 'isimsiz')}): {type(exc).__name__}: {exc}")
    return restored


async def restore_welcome_screen(
    target: discord.Guild,
    row: dict[str, Any] | None,
    channel_map: dict[str, Any],
    emoji_map: dict[str, discord.Emoji],
    warnings: list[str],
) -> None:
    if not row:
        return
    if "COMMUNITY" not in target.features:
        warnings.append("Hos geldin ekrani atlandi; hedef sunucuda Community etkin degil.")
        return
    welcome_channels = []
    for item in row.get("welcome_channels", []):
        channel = channel_map.get(str(item.get("channel_id")))
        if channel is None:
            warnings.append("Hos geldin ekraninda hedefte bulunmayan bir kanal atlandi.")
            continue
        emoji = resolve_emoji_reference(item.get("emoji"), emoji_map, warnings, "Hos geldin ekrani emojisi")
        try:
            welcome_channels.append(discord.WelcomeChannel(
                channel=channel,
                description=item.get("description") or "",
                emoji=emoji,
            ))
        except (TypeError, ValueError) as exc:
            warnings.append(f"Hos geldin kanali hazirlanamadi: {type(exc).__name__}: {exc}")
    try:
        await await_with_progress(target.edit_welcome_screen(
            description=row.get("description") or "",
            welcome_channels=welcome_channels,
            enabled=bool(row.get("enabled", False)),
            reason=AUDIT_REASON,
        ), "Hoş geldin ekranını uygulama")
    except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
        warnings.append(f"Hos geldin ekrani uygulanamadi: {type(exc).__name__}: {exc}")


async def restore_onboarding(
    target: discord.Guild,
    row: dict[str, Any] | None,
    role_map: dict[str, discord.Role],
    channel_map: dict[str, Any],
    emoji_map: dict[str, discord.Emoji],
    warnings: list[str],
) -> None:
    if not row:
        return
    if "COMMUNITY" not in target.features:
        warnings.append("Onboarding atlandi; hedef sunucuda Community etkin degil.")
        return
    try:
        prompts = []
        for prompt_row in row.get("prompts", []):
            options = []
            for option_row in prompt_row.get("options", []):
                mapped_channels = [channel_map[cid] for cid in option_row.get("channel_ids", []) if cid in channel_map]
                mapped_roles = [role_map[rid] for rid in option_row.get("role_ids", []) if rid in role_map]
                if len(mapped_channels) != len(option_row.get("channel_ids", [])) or len(mapped_roles) != len(option_row.get("role_ids", [])):
                    warnings.append(f"Onboarding '{prompt_row.get('title')}': eslesmeyen kanal/roller atlandi.")
                emoji = resolve_emoji_reference(option_row.get("emoji"), emoji_map, warnings, "Onboarding secenegi emojisi")
                options.append(discord.OnboardingPromptOption(
                    title=str(option_row["title"]),
                    description=option_row.get("description"),
                    emoji=emoji,
                    channels=mapped_channels,
                    roles=mapped_roles,
                ))
            prompts.append(discord.OnboardingPrompt(
                type=discord.OnboardingPromptType(int(prompt_row["type"])),
                title=str(prompt_row["title"]),
                options=options,
                single_select=bool(prompt_row.get("single_select", True)),
                required=bool(prompt_row.get("required", True)),
                in_onboarding=bool(prompt_row.get("in_onboarding", True)),
            ))
        default_channels = [channel_map[cid] for cid in row.get("default_channel_ids", []) if cid in channel_map]
        if len(default_channels) != len(row.get("default_channel_ids", [])):
            warnings.append("Onboarding: hedefte bulunmayan varsayilan kanallar atlandi.")
        await await_with_progress(target.edit_onboarding(
            prompts=prompts,
            default_channels=default_channels,
            enabled=bool(row.get("enabled", False)),
            mode=discord.OnboardingMode(int(row.get("mode", 0))),
            reason=AUDIT_REASON,
        ), "Onboarding ayarlarını uygulama")
    except (discord.Forbidden, discord.HTTPException, TypeError, ValueError, AttributeError) as exc:
        warnings.append(f"Onboarding ayarlari uygulanamadi (Discord'un Community/onboarding kosullari da etkili olabilir): {type(exc).__name__}: {exc}")


async def restore_member_roles(
    target: discord.Guild,
    rows: list[dict[str, Any]],
    role_map: dict[str, discord.Role],
    warnings: list[str],
) -> int:
    restored = 0
    total = len(rows)
    print(f"\nÜye rol atamaları geri yükleniyor ({total} üye kaydı)...", flush=True)
    for index, row in enumerate(rows, start=1):
        await progress_item(index, total, f"üye rol ataması: {row.get('user_id', '?')}", every=25)
        user_id = str(row.get("user_id", ""))
        source_role_ids = [str(rid) for rid in row.get("role_ids", [])]
        missing_role_ids = [rid for rid in source_role_ids if rid not in role_map]
        if missing_role_ids:
            warnings.append(f"Üye {user_id}: yönetilen/aktarılmayan {len(missing_role_ids)} rol atlandı.")
        mapped_roles = [role_map[rid] for rid in source_role_ids if rid in role_map]
        if not mapped_roles:
            continue
        try:
            member = target.get_member(int(user_id))
            if member is None:
                member = await await_with_progress(target.fetch_member(int(user_id)), f"üye {user_id} bilgisi")
            # Add the source roles; do not remove any target-side roles that may be managed
            # by integrations or already assigned for unrelated reasons.
            existing_ids = {role.id for role in member.roles}
            roles_to_add = [role for role in mapped_roles if role.id not in existing_ids]
            if roles_to_add:
                await await_with_progress(member.add_roles(*roles_to_add, reason=AUDIT_REASON), f"üye {user_id} rollerini atama")
            restored += 1
        except discord.NotFound:
            warnings.append(f"Üye rolü atlanır; kullanıcı hedef sunucuda değil: {user_id}")
        except (discord.Forbidden, discord.HTTPException) as exc:
            warnings.append(f"Üye rolü uygulanamadı ({user_id}): {type(exc).__name__}: {exc}")
    return restored


def forum_tags(
    rows: list[dict[str, Any]],
    emoji_map: dict[str, discord.Emoji],
    warnings: list[str],
    channel_name: str,
) -> list[discord.ForumTag]:
    tags: list[discord.ForumTag] = []
    for row in rows:
        try:
            emoji = resolve_emoji_reference(row.get("emoji"), emoji_map, warnings, f"Forum etiketi {channel_name}/{row.get('name')}")
            tags.append(discord.ForumTag(
                name=row["name"],
                moderated=bool(row.get("moderated", False)),
                emoji=emoji,
            ))
        except Exception as exc:
            warnings.append(f"Forum etiketi aktarılamadı ({channel_name}/{row.get('name')}): {type(exc).__name__}: {exc}")
    return tags


async def restore_channels(
    target: discord.Guild,
    channel_rows: list[dict[str, Any]],
    role_map: dict[str, discord.Role],
    source_guild_id: str,
    warnings: list[str],
    emoji_map: dict[str, discord.Emoji],
) -> dict[str, Any]:
    channel_map: dict[str, Any] = {}
    member_cache: dict[int, discord.Member | None] = {}

    categories = [row for row in channel_rows if row["type"] == "category"]
    normal_channels = [row for row in channel_rows if row["type"] != "category"]
    total_channels = len(channel_rows)
    completed_channels = 0
    print(f"\nKanallar ve izinler geri yükleniyor: {len(categories)} kategori, {len(normal_channels)} kanal...", flush=True)

    for index, row in enumerate(sorted(categories, key=lambda item: (item.get("position", 0), item["name"].lower())), start=1):
        completed_channels += 1
        await progress_item(completed_channels, total_channels, f"kategori: {row['name']}", every=5)
        overwrites = await build_overwrites(target, row.get("overwrites", []), role_map, source_guild_id, warnings, member_cache)
        channel = matching_channel(target, row, None)
        try:
            if channel is None:
                channel = await await_with_progress(target.create_category(
                    name=row["name"], overwrites=overwrites, position=int(row.get("position", 0)), reason=AUDIT_REASON
                ), f"kategori oluşturma: {row['name']}")
            else:
                channel = await await_with_progress(channel.edit(name=row["name"], overwrites=overwrites, position=int(row.get("position", 0)), reason=AUDIT_REASON), f"kategori güncelleme: {row['name']}")
            channel_map[str(row["id"])] = channel
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
            warnings.append(f"Kategori oluşturulamadı/güncellenemedi ({row['name']}): {type(exc).__name__}: {exc}")

    for row in sorted(normal_channels, key=lambda item: (str(item.get("category_id") or ""), item.get("position", 0), item["name"].lower())):
        completed_channels += 1
        await progress_item(completed_channels, total_channels, f"kanal: {row['name']}", every=5)
        parent = channel_map.get(str(row.get("category_id"))) if row.get("category_id") else None
        overwrites = await build_overwrites(target, row.get("overwrites", []), role_map, source_guild_id, warnings, member_cache)
        existing = matching_channel(target, row, parent)
        typ = row["type"]
        options: dict[str, Any] = {
            "name": row["name"],
            "category": parent,
            "overwrites": overwrites,
            "position": int(row.get("position", 0)),
            "reason": AUDIT_REASON,
        }
        try:
            if typ in ("text", "news"):
                extra = {
                    "topic": row.get("topic"),
                    "slowmode_delay": int(row.get("slowmode_delay", 0)),
                    "nsfw": bool(row.get("nsfw", False)),
                    "default_auto_archive_duration": int(row.get("default_auto_archive_duration", 1440)),
                    "default_thread_slowmode_delay": int(row.get("default_thread_slowmode_delay", 0)),
                }
                if existing is None:
                    try:
                        channel = await await_with_progress(target.create_text_channel(**options, **extra, news=(typ == "news")), f"metin kanalı oluşturma: {row['name']}")
                    except discord.HTTPException:
                        if typ != "news":
                            raise
                        warnings.append(f"Duyuru kanalı normal metin kanalı olarak oluşturuldu: {row['name']}")
                        channel = await await_with_progress(target.create_text_channel(**options, **extra, news=False), f"metin kanalı oluşturma: {row['name']}")
                else:
                    if typ == "news" and not existing.is_news():
                        options["type"] = discord.ChannelType.news
                    elif typ == "text" and existing.is_news():
                        options["type"] = discord.ChannelType.text
                    channel = await await_with_progress(existing.edit(**options, **extra), f"kanal güncelleme: {row['name']}")
            elif typ == "voice":
                extra = {
                    "bitrate": int(row.get("bitrate", 64000)),
                    "user_limit": int(row.get("user_limit", 0)),
                    "rtc_region": row.get("rtc_region"),
                    "nsfw": bool(row.get("nsfw", False)),
                }
                if row.get("video_quality_mode") is not None:
                    extra["video_quality_mode"] = discord.VideoQualityMode(int(row["video_quality_mode"]))
                if existing is None:
                    channel = await await_with_progress(target.create_voice_channel(**options, **extra), f"ses kanalı oluşturma: {row['name']}")
                else:
                    channel = await await_with_progress(existing.edit(**options, **extra), f"kanal güncelleme: {row['name']}")
            elif typ == "stage":
                extra = {
                    "topic": row.get("topic") or "",
                    "bitrate": int(row.get("bitrate", 64000)),
                    "user_limit": int(row.get("user_limit", 0)),
                    "rtc_region": row.get("rtc_region"),
                    "nsfw": bool(row.get("nsfw", False)),
                }
                if row.get("video_quality_mode") is not None:
                    extra["video_quality_mode"] = discord.VideoQualityMode(int(row["video_quality_mode"]))
                if existing is None:
                    channel = await await_with_progress(target.create_stage_channel(**options, **extra), f"Stage kanalı oluşturma: {row['name']}")
                else:
                    channel = await await_with_progress(existing.edit(**options, **extra), f"kanal güncelleme: {row['name']}")
            elif typ in ("forum", "media"):
                extra = {
                    "topic": row.get("topic"),
                    "slowmode_delay": int(row.get("slowmode_delay", 0)),
                    "nsfw": bool(row.get("nsfw", False)),
                    "default_auto_archive_duration": int(row.get("default_auto_archive_duration", 1440)),
                    "default_thread_slowmode_delay": int(row.get("default_thread_slowmode_delay", 0)),
                    "available_tags": forum_tags(row.get("available_tags", []), emoji_map, warnings, row["name"]),
                }
                if row.get("default_sort_order") is not None:
                    try:
                        extra["default_sort_order"] = discord.ForumOrderType(int(row["default_sort_order"]))
                    except (TypeError, ValueError):
                        warnings.append(f"Forum sıralama ayarı okunamadı: {row['name']}")
                if row.get("default_reaction_emoji"):
                    resolved_reaction = resolve_emoji_reference(row.get("default_reaction_emoji"), emoji_map, warnings, f"Forum varsayılan tepkisi {row['name']}")
                    if resolved_reaction is not None:
                        extra["default_reaction_emoji"] = resolved_reaction
                if typ == "forum" and row.get("default_layout") is not None:
                    try:
                        extra["default_layout"] = discord.ForumLayoutType(int(row["default_layout"]))
                    except (TypeError, ValueError):
                        warnings.append(f"Forum görünüm düzeni okunamadı: {row['name']}")
                if existing is None:
                    channel = await await_with_progress(target.create_forum(**options, **extra, media=(typ == "media")), f"forum kanalı oluşturma: {row['name']}")
                else:
                    channel = await await_with_progress(existing.edit(**options, **extra), f"kanal güncelleme: {row['name']}")
            else:
                warnings.append(f"Bilinmeyen kanal türü atlandı: {row['name']} ({typ})")
                continue
            channel_map[str(row["id"])] = channel
        except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
            warnings.append(f"Kanal oluşturulamadı/güncellenemedi ({row['name']}): {type(exc).__name__}: {exc}")

    # Apply channel ordering after every channel exists. discord.py 2.7.1 does
    # not expose Guild.edit_channel_positions(); its own GuildChannel.move() uses
    # HTTPClient.bulk_channel_update() underneath. Use that same pinned-library
    # endpoint once with position-only payloads, preserving the existing grouped
    # position plan and never sending permission_overwrites/parent_id fields.
    try:
        position_groups: dict[str, list[tuple[int, Any]]] = {}
        for row in channel_rows:
            channel = channel_map.get(str(row["id"]))
            if channel is None:
                continue
            parent_key = str(row.get("category_id") or "__root__")
            position_groups.setdefault(parent_key, []).append((int(row.get("position", 0)), channel))

        position_payload: list[dict[str, int]] = []
        for group in position_groups.values():
            for new_position, (_, channel) in enumerate(sorted(group, key=lambda item: (item[0], item[1].id))):
                position_payload.append({"id": int(channel.id), "position": int(new_position)})

        if position_payload:
            http_client = getattr(getattr(target, "_state", None), "http", None)
            bulk_update = getattr(http_client, "bulk_channel_update", None)
            if not callable(bulk_update):
                raise AttributeError("discord.py HTTPClient.bulk_channel_update is unavailable")
            await await_with_progress(
                bulk_update(target.id, position_payload, reason=AUDIT_REASON),
                "kanal/kategori sıralamasını uygulama",
            )
            print(f"  [OK] Kanal/kategori sıralaması uygulandı: {len(position_payload)}", flush=True)
    except Exception as exc:
        # A position-only operation must never abort member roles, server
        # identity/images, AutoMod, or any later restore stage.
        warnings.append(f"Kanal/kategori sıralaması tam uygulanamadı: {type(exc).__name__}: {exc}")
        print(
            f"  [UYARI] Kanal/kategori sıralaması tam uygulanamadı: {type(exc).__name__}: {exc}. "
            "Geri yüklemenin diğer aşamalarına devam ediliyor.",
            flush=True,
        )

    return channel_map


async def inspect_target_cleanup(target: discord.Guild) -> tuple[list[Any], list[discord.Role], list[str], list[Any]]:
    """Preflight a destructive target cleanup without changing the server."""
    me = target.me
    if me is None:
        raise RuntimeError("Botun hedef sunucudaki üye kaydı bulunamadı; güvenli temizleme yapılamıyor.")

    permissions = me.guild_permissions
    if not permissions.manage_channels:
        raise RuntimeError("Botta Kanalları Yönet (Manage Channels) izni yok. Hiçbir şey silinmedi.")
    if not permissions.manage_roles:
        raise RuntimeError("Botta Rolleri Yönet (Manage Roles) izni yok. Hiçbir şey silinmedi.")
    if not permissions.manage_guild:
        raise RuntimeError("AutoMod ve sunucu güvenlik ayarlarını da temizleyebilmek için botta Sunucuyu Yönet (Manage Server) izni gerekiyor. Hiçbir şey silinmedi.")
    try:
        automod_rules = await target.fetch_automod_rules()
    except discord.NotFound:
        automod_rules = []
    except (discord.Forbidden, discord.HTTPException) as exc:
        raise RuntimeError(f"Hedef sunucunun AutoMod kuralları kontrol edilemedi; güvenli temizleme durduruldu: {type(exc).__name__}: {exc}") from exc

    # Refresh both role and bot-member data before checking hierarchy. Role positions
    # can be tied, so use discord.py's Role comparisons rather than (position, id).
    try:
        target_roles = await target.fetch_roles()
        fresh_me = await target.fetch_member(me.id)
    except (discord.Forbidden, discord.HTTPException) as exc:
        raise RuntimeError(
            f"Hedef sunucunun güncel rol hiyerarşisi okunamadı; güvenli temizleme durduruldu: "
            f"{type(exc).__name__}: {exc}. Hiçbir şey silinmedi."
        ) from exc

    bot_role_ids = {role.id for role in fresh_me.roles if not role.is_default()}
    bot_roles = [role for role in target_roles if role.id in bot_role_ids]
    bot_top_role = max(bot_roles, default=None)
    if bot_top_role is None:
        raise RuntimeError("Botun yönetim rolü belirlenemedi. Hiçbir şey silinmedi.")

    # Roles above (or equal to) the bot's highest role cannot be managed.
    # Detect them before deleting anything to avoid a knowingly partial cleanup.
    hierarchy_blockers = [
        role for role in target_roles
        if not role.is_default()
        and not role.managed
        and role.id not in bot_role_ids
        and role >= bot_top_role
    ]
    if hierarchy_blockers:
        names = ", ".join(role.name for role in sorted(hierarchy_blockers, reverse=True)[:10])
        raise RuntimeError(
            "Botun en yüksek rolünün üstünde/eşitinde silinemeyecek normal roller var: "
            f"{names}. Bot rolünü hedef sunucuda bu rollerin üstüne taşıyıp yeniden dene. Hiçbir şey silinmedi."
        )

    channels = sorted(
        list(target.channels),
        key=lambda channel: (isinstance(channel, discord.CategoryChannel), channel.position, channel.id),
    )
    channel_blockers = []
    for channel in channels:
        try:
            if not channel.permissions_for(me).manage_channels:
                channel_blockers.append(getattr(channel, "name", str(channel.id)))
        except Exception:
            channel_blockers.append(getattr(channel, "name", str(channel.id)))
    if channel_blockers:
        names = ", ".join(channel_blockers[:10])
        suffix = f" (+{len(channel_blockers) - 10})" if len(channel_blockers) > 10 else ""
        raise RuntimeError(
            (f"Botun silemediği kanallar/kategoriler var: {names}{suffix}. Kanal izinlerini düzeltmeden hedef temizliği başlatılmadı. Hiçbir şey silinmedi."
             if LANGUAGE == "tr" else
             f"Some target channels/categories cannot be managed by the bot: {names}{suffix}. Target cleanup was not started. Nothing was deleted.")
        )
    deletable_roles = [
        role for role in target_roles
        if not role.is_default() and not role.managed and role.id not in bot_role_ids
    ]
    preserved = []
    preserved_managed = [role.name for role in target_roles if role.managed]
    preserved_bot = [role.name for role in target_roles if role.id in bot_role_ids]
    if preserved_bot:
        preserved.append("Botun çalışması için korunan roller: " + ", ".join(preserved_bot))
    if preserved_managed:
        preserved.append("Discord/entegrasyon tarafından yönetildiği için korunan roller: " + ", ".join(preserved_managed))
    return channels, deletable_roles, preserved, automod_rules


async def patch_guild_channel_id_fields(
    target: discord.Guild,
    updates: dict[str, int | None],
    label: str,
) -> dict[str, Any]:
    """Patch nullable guild channel ID fields through discord.py's HTTP layer.

    discord.py 2.7.1 Guild.edit(safety_alerts_channel=None) has a serializer bug:
    it still accesses safety_alerts_channel.id after checking for None. The
    underlying HTTPClient.edit_guild accepts the raw nullable *_channel_id fields
    and uses the same authenticated, rate-limit-aware REST client.
    """
    if not updates:
        return {}

    http = getattr(getattr(target, "_state", None), "http", None)
    edit_guild = getattr(http, "edit_guild", None)
    get_guild = getattr(http, "get_guild", None)
    if not callable(edit_guild) or not callable(get_guild):
        raise RuntimeError(
            "Unsupported discord.py HTTP client: raw guild channel-reference updates are unavailable."
            if LANGUAGE == "en" else
            "Desteklenmeyen discord.py HTTP istemcisi: ham sunucu kanal referansı güncellemesi kullanılamıyor."
        )

    try:
        await await_with_progress(
            edit_guild(target.id, reason=AUDIT_REASON, **updates),
            label,
        )
        verified = await await_with_progress(
            get_guild(target.id, with_counts=False),
            (label + " verification") if LANGUAGE == "en" else (label + " doğrulama"),
        )
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, discord.HTTPException):
            detail += (
                f" | HTTP {getattr(exc, 'status', '?')}, "
                f"Discord code {getattr(exc, 'code', '?')}, "
                f"response: {getattr(exc, 'text', '')}"
            )
        raise RuntimeError(
            (f"Guild channel-reference update failed: {detail}" if LANGUAGE == "en" else
             f"Sunucu kanal referansı güncellenemedi: {detail}")
        ) from exc

    unresolved = []
    for key, expected in updates.items():
        actual = verified.get(key)
        matches = (actual is None) if expected is None else (str(actual) == str(expected))
        if not matches:
            unresolved.append(f"{key} (expected {expected!r}, received {actual!r})")

    if unresolved:
        raise RuntimeError(
            ("Discord did not confirm guild channel-reference updates: " + ", ".join(unresolved)
             if LANGUAGE == "en" else
             "Discord sunucu kanal referansı değişikliklerini doğrulamadı: " + ", ".join(unresolved))
        )

    cache_fields = {
        "afk_channel_id": "_afk_channel_id",
        "system_channel_id": "_system_channel_id",
        "rules_channel_id": "_rules_channel_id",
        "public_updates_channel_id": "_public_updates_channel_id",
        "safety_alerts_channel_id": "_safety_alerts_channel_id",
    }
    for key, value in updates.items():
        cache_name = cache_fields.get(key)
        if cache_name and hasattr(target, cache_name):
            setattr(target, cache_name, int(value) if value is not None else None)

    return verified


async def detach_target_channel_references(
    target: discord.Guild,
    channels: list[Any],
) -> list[str]:
    """Clear guild settings that still point to channels scheduled for deletion."""
    deleting_ids = {int(channel.id) for channel in channels}
    reference_fields = (
        ("afk_channel", "AFK"),
        ("system_channel", "system/welcome"),
        ("rules_channel", "Community rules"),
        ("public_updates_channel", "Community updates"),
        ("safety_alerts_channel", "safety alerts"),
        ("widget_channel", "widget"),
    )
    api_field_map = {
        "afk_channel": "afk_channel_id",
        "system_channel": "system_channel_id",
        "rules_channel": "rules_channel_id",
        "public_updates_channel": "public_updates_channel_id",
        "safety_alerts_channel": "safety_alerts_channel_id",
    }

    fields_to_clear: dict[str, None] = {}
    labels_to_clear: list[str] = []
    for field_name, label in reference_fields:
        channel = getattr(target, field_name, None)
        channel_id = getattr(channel, "id", None)
        if channel_id is not None and int(channel_id) in deleting_ids:
            fields_to_clear[field_name] = None
            labels_to_clear.append(label)

    if not fields_to_clear:
        return []

    label = (
        "hedef sunucu kanal referanslarını temizleme"
        if LANGUAGE == "tr" else
        "clearing target server channel references"
    )
    try:
        # Use the HTTPClient directly for nullable guild channel IDs. In
        # discord.py 2.7.1 Guild.edit(safety_alerts_channel=None) raises an
        # AttributeError while serializing the None value (it still reads .id).
        raw_updates = {
            api_field_map[field_name]: None
            for field_name in fields_to_clear
            if field_name in api_field_map
        }
        if raw_updates:
            await patch_guild_channel_id_fields(target, raw_updates, label)

        # Widget settings use a separate endpoint; Guild.edit handles None here.
        if "widget_channel" in fields_to_clear:
            await await_with_progress(
                target.edit(
                    widget_channel=None,
                    reason=AUDIT_REASON + " (detach widget channel before clean restore)",
                ),
                ("clearing target widget channel" if LANGUAGE == "en" else "hedef widget kanalını temizleme"),
            )
            if hasattr(target, "_widget_channel_id"):
                target._widget_channel_id = None
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, discord.HTTPException):
            detail += (
                f" | HTTP {getattr(exc, 'status', '?')}, "
                f"Discord code {getattr(exc, 'code', '?')}, "
                f"response: {getattr(exc, 'text', '')}"
            )
        raise RuntimeError(
            (
                "Hedef sunucudaki kanal ayar referansları temizlenemedi; hiçbir kanal veya rol silinmedi. "
                f"Etkilenen ayarlar: {', '.join(labels_to_clear)}. Ayrıntı: {detail}"
            ) if LANGUAGE == "tr" else (
                "Target channel references could not be cleared; no channels or roles were deleted. "
                f"Affected settings: {', '.join(labels_to_clear)}. Details: {detail}"
            )
        ) from exc

    print(
        ("Temizlik öncesi kanal referansları kaldırıldı: " if LANGUAGE == "tr" else
         "Detached channel references before cleanup: ") + ", ".join(labels_to_clear),
        flush=True,
    )
    return labels_to_clear


async def clean_target_structure(
    target: discord.Guild,
    channels: list[Any],
    roles: list[discord.Role],
    automod_rules: list[Any],
    warnings: list[str],
) -> tuple[int, int, int]:
    """Delete target channels first, then manageable non-managed roles."""
    deleted_channels = 0
    deleted_roles = 0

    # Clear special guild channel references before deleting channels. Discord
    # rejects DELETE for the active Community Rules/Updates channels.
    await detach_target_channel_references(target, channels)

    deleted_automod = await clean_target_automod_rules(target, automod_rules, warnings)
    print(f"Eski AutoMod kurali silindi: {deleted_automod}/{len(automod_rules)}", flush=True)
    print("\nHedef sunucunun mevcut kanalları siliniyor...", flush=True)
    for channel in channels:
        try:
            await channel.delete(reason=AUDIT_REASON + " (replace target structure)")
            # The REST delete call does not synchronously guarantee cache eviction.
            # Remove it locally so restore_channels cannot mistake it for an existing channel.
            target._remove_channel(channel)
            target._remove_threads_by_channel(channel.id)
            deleted_channels += 1
        except discord.NotFound:
            # It may have been removed between preflight and the delete request.
            deleted_channels += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            detail = (
                f"Eski kanal silinemedi ({getattr(channel, 'name', channel.id)}, ID {channel.id}): "
                f"{type(exc).__name__}: {exc}"
            )
            if isinstance(exc, discord.HTTPException):
                detail += (
                    f" | HTTP {getattr(exc, 'status', '?')}, "
                    f"Discord code {getattr(exc, 'code', '?')}, "
                    f"response: {getattr(exc, 'text', '')}"
                )
            warnings.append(detail)
            print("[KANAL SİLME HATASI] " + detail if LANGUAGE == "tr" else "[CHANNEL DELETE ERROR] " + detail, flush=True)

    print("Eski yönetilebilir roller siliniyor...")
    for role in sorted(roles, key=lambda item: (item.position, item.id)):
        try:
            await role.delete(reason=AUDIT_REASON + " (replace target structure)")
            # Role.delete performs the REST request; evict the stale cached role as well.
            try:
                target._remove_role(role.id)
            except KeyError:
                pass  # The gateway may already have removed it.
            deleted_roles += 1
        except discord.NotFound:
            deleted_roles += 1
        except (discord.Forbidden, discord.HTTPException) as exc:
            detail = f"Eski rol silinemedi ({role.name}, ID {role.id}): {type(exc).__name__}: {exc}"
            if isinstance(exc, discord.HTTPException):
                detail += (
                    f" | HTTP {getattr(exc, 'status', '?')}, "
                    f"Discord code {getattr(exc, 'code', '?')}, "
                    f"response: {getattr(exc, 'text', '')}"
                )
            warnings.append(detail)
            print("[ROL SİLME HATASI] " + detail if LANGUAGE == "tr" else "[ROLE DELETE ERROR] " + detail, flush=True)

    # Refresh the library caches so restore does not try to edit objects that were deleted.
    try:
        await target.fetch_channels()
    except (discord.Forbidden, discord.HTTPException) as exc:
        warnings.append(f"Kanal listesi temizleme sonrası yenilenemedi: {type(exc).__name__}: {exc}")
    try:
        await target.fetch_roles()
    except (discord.Forbidden, discord.HTTPException) as exc:
        warnings.append(f"Rol listesi temizleme sonrası yenilenemedi: {type(exc).__name__}: {exc}")

    return deleted_channels, deleted_roles, deleted_automod


async def apply_guild_edit(
    target: discord.Guild,
    kwargs: dict[str, Any],
    label: str,
    warnings: list[str],
) -> discord.Guild:
    """Apply one independent guild update without blocking unrelated settings."""
    if not kwargs:
        return target
    try:
        updated = await await_with_progress(target.edit(**kwargs, reason=AUDIT_REASON), label)
        # discord.py documents that Guild.edit() may return a partial Guild without
        # full feature data. Keep the original cached object (including features)
        # for later eligibility checks; copy back only fields we intentionally changed.
        for field in ("name", "description"):
            if field in kwargs and hasattr(updated, field):
                try:
                    setattr(target, field, getattr(updated, field))
                except (AttributeError, TypeError):
                    pass
        print(f"  [OK] {label}", flush=True)
        return target
    except Exception as exc:
        warnings.append(f"{label} uygulanamadı: {type(exc).__name__}: {exc}")
        print(f"  [UYARI] {label} uygulanamadı: {type(exc).__name__}: {exc}")
        return target


async def restore_guild_settings(
    target: discord.Guild,
    source: dict[str, Any],
    archive: zipfile.ZipFile,
    channel_map: dict[str, Any],
    warnings: list[str],
    target_features_override: set[str] | None = None,
) -> discord.Guild:
    """Restore server settings in isolated calls so a rejected field does not block others."""
    source_is_community = bool(source.get("community_enabled"))
    # Capture complete feature entitlements before any Guild.edit() call. The
    # object returned by Guild.edit() may be partial and omit feature fields.
    target_features = set(target_features_override or getattr(target, "features", []) or [])
    if not target_features:
        target_features = set(getattr(target, "features", []) or [])
    print("\nSunucu kimliği ve ayarları geri yükleniyor...")
    print("Hedef sunucu görsel özellikleri: " + (", ".join(sorted(target_features)) if target_features else "Discord özellik listesi boş/erişilemiyor"))
    identity_report = [
        ("SERVER IDENTITY TRANSFER REPORT" if LANGUAGE == "en" else "SUNUCU KİMLİĞİ AKTARIM RAPORU"),
        (f"Target guild ID: {target.id}" if LANGUAGE == "en" else f"Hedef sunucu ID: {target.id}"),
        (f"Target features: {', '.join(sorted(target_features)) or '(none returned)'}" if LANGUAGE == "en" else f"Hedef özellikler: {', '.join(sorted(target_features)) or '(Discord özellik döndürmedi)'}"),
        "",
    ]

    # Restore the name alone. A bad setting or channel ID must not block it.
    if source.get("name"):
        desired_name = str(source["name"])
        target = await apply_guild_edit(target, {"name": desired_name}, "Sunucu adı", warnings)
        identity_report.append(
            f"Server name: requested '{desired_name}'; response/cache name: '{getattr(target, 'name', '')}'"
            if LANGUAGE == "en" else
            f"Sunucu adı: '{desired_name}' istendi; yanıt/önbellek adı: '{getattr(target, 'name', '')}'"
        )
    else:
        identity_report.append("Server name: missing from backup manifest" if LANGUAGE == "en" else "Sunucu adı: yedek manifestinde bulunamadı")

    moderation_kwargs: dict[str, Any] = {}
    if source.get("verification_level") is not None:
        moderation_kwargs["verification_level"] = discord.VerificationLevel(int(source["verification_level"]))
    if source.get("default_notifications") is not None:
        moderation_kwargs["default_notifications"] = discord.NotificationLevel(int(source["default_notifications"]))
    if source.get("explicit_content_filter") is not None:
        moderation_kwargs["explicit_content_filter"] = discord.ContentFilter(int(source["explicit_content_filter"]))
    if source.get("afk_timeout") is not None:
        moderation_kwargs["afk_timeout"] = int(source["afk_timeout"])
    target = await apply_guild_edit(target, moderation_kwargs, "Doğrulama/bildirim/içerik filtresi/AFK süresi", warnings)

    # Restore channel references one by one so one missing reference cannot block another.
    for source_key, target_key, label in (
        ("afk_channel_id", "afk_channel", "AFK kanalı"),
        ("system_channel_id", "system_channel", "Sistem kanalı"),
    ):
        if source_key in source:
            source_id = source.get(source_key)
            mapped = channel_map.get(str(source_id)) if source_id else None
            if source_id and mapped is None:
                warnings.append(f"{label} eşleştirilemedi; hedefte boş bırakıldı.")
            target = await apply_guild_edit(target, {target_key: mapped}, label, warnings)

    if source.get("system_channel_flags") is not None:
        try:
            flags = discord.SystemChannelFlags(int(source["system_channel_flags"]))
            target = await apply_guild_edit(target, {"system_channel_flags": flags}, "Sistem kanalı bildirim tercihleri", warnings)
        except (AttributeError, TypeError, ValueError) as exc:
            warnings.append(f"Sistem kanalı bildirim tercihleri okunamadı: {type(exc).__name__}: {exc}")

    security_kwargs: dict[str, Any] = {}
    for key in ("invites_disabled", "raid_alerts_disabled"):
        if source.get(key) is not None:
            security_kwargs[key] = bool(source[key])
    target = await apply_guild_edit(target, security_kwargs, "Davet ve raid-alert güvenlik ayarları", warnings)

    widget_kwargs: dict[str, Any] = {}
    if source.get("widget_enabled") is not None:
        widget_kwargs["widget_enabled"] = bool(source["widget_enabled"])
    if "widget_channel_id" in source:
        widget_id = source.get("widget_channel_id")
        widget_kwargs["widget_channel"] = channel_map.get(str(widget_id)) if widget_id else None
        if widget_id and widget_kwargs["widget_channel"] is None:
            warnings.append("Widget kanalı eşleştirilemedi; hedefte boş bırakıldı.")
    target = await apply_guild_edit(target, widget_kwargs, "Sunucu widget ayarları", warnings)

    if source.get("premium_progress_bar_enabled") is not None:
        target = await apply_guild_edit(
            target,
            {"premium_progress_bar_enabled": bool(source["premium_progress_bar_enabled"])},
            "Boost ilerleme çubuğu", warnings,
        )

    # Community's rules channel is a channel reference. Membership Screening form
    # contents are a separate Discord feature and are not available through the
    # currently documented bot API.
    target_is_community = "COMMUNITY" in target_features
    if source_is_community:
        source_rules_id = source.get("rules_channel_id")
        source_updates_id = source.get("public_updates_channel_id")
        source_safety_id = source.get("safety_alerts_channel_id")
        mapped_rules = channel_map.get(str(source_rules_id)) if source_rules_id else None
        mapped_updates = channel_map.get(str(source_updates_id)) if source_updates_id else None
        mapped_safety = channel_map.get(str(source_safety_id)) if source_safety_id else None

        if source_rules_id and mapped_rules is None:
            warnings.append("Kurallar kanalı oluşturulamadı/eşleştirilemedi.")
        if source_updates_id and mapped_updates is None:
            warnings.append("Topluluk duyuruları kanalı oluşturulamadı/eşleştirilemedi.")
        if source_safety_id and mapped_safety is None:
            warnings.append("Güvenlik uyarıları kanalı oluşturulamadı/eşleştirilemedi.")

        community_kwargs: dict[str, Any] = {}
        if "description" in source:
            community_kwargs["description"] = source.get("description")
        if source.get("preferred_locale"):
            try:
                community_kwargs["preferred_locale"] = discord.Locale(str(source["preferred_locale"]))
            except (TypeError, ValueError) as exc:
                warnings.append(f"Sunucu dili okunamadı: {type(exc).__name__}: {exc}")
        if source_rules_id or target_is_community:
            community_kwargs["rules_channel"] = mapped_rules
        if source_updates_id or target_is_community:
            community_kwargs["public_updates_channel"] = mapped_updates
        # discord.py 2.7.1 Guild.edit() mishandles safety_alerts_channel=None;
        # that nullable field is restored through HTTPClient.edit_guild below.
        community_update_eligible = target_is_community

        if not target_is_community:
            bot_member = getattr(target, "me", None)
            has_admin = bool(bot_member and bot_member.guild_permissions.administrator)
            if mapped_rules is None or mapped_updates is None:
                warnings.append("Community açılamadı: Kurallar ve Topluluk Duyuruları kanallarının ikisi de hedefte bulunmalı.")
            elif not has_admin:
                warnings.append("Community açılamadı: Discord bu değişiklik için botta Administrator izni istiyor.")
            else:
                community_kwargs["community"] = True
                community_update_eligible = True
                target = await apply_guild_edit(target, community_kwargs, "Community, açıklama, dil ve kurallar/duyuru kanalları", warnings)
        else:
            target = await apply_guild_edit(target, community_kwargs, "Community açıklaması, dil ve kurallar/duyuru kanalları", warnings)

        if "safety_alerts_channel_id" in source:
            if community_update_eligible:
                safety_value = int(mapped_safety.id) if mapped_safety is not None else None
                try:
                    await patch_guild_channel_id_fields(
                        target,
                        {"safety_alerts_channel_id": safety_value},
                        ("restoring safety alerts channel" if LANGUAGE == "en" else "güvenlik uyarıları kanalını geri yükleme"),
                    )
                    print("  [OK] Safety alerts channel" if LANGUAGE == "en" else "  [OK] Güvenlik uyarıları kanalı", flush=True)
                except Exception as exc:
                    warnings.append(
                        (f"Safety alerts channel could not be restored: {type(exc).__name__}: {exc}" if LANGUAGE == "en" else
                         f"Güvenlik uyarıları kanalı geri yüklenemedi: {type(exc).__name__}: {exc}")
                    )
            else:
                warnings.append(
                    "Safety alerts channel was not restored because Community could not be enabled on the target."
                    if LANGUAGE == "en" else
                    "Hedefte Community açılamadığı için güvenlik uyarıları kanalı geri yüklenmedi."
                )

        # Discoverability has separate eligibility requirements; isolate its failure.
        if source.get("discoverable") is not None:
            target = await apply_guild_edit(
                target, {"discoverable": bool(source["discoverable"])}, "Sunucu keşfedilebilirlik ayarı", warnings
            )
    elif target_is_community:
        bot_member = getattr(target, "me", None)
        if bot_member and bot_member.guild_permissions.administrator:
            target = await apply_guild_edit(target, {"community": False}, "Community özelliğini kapatma", warnings)
        else:
            warnings.append("Hedefte Community açık, kaynakta kapalı; botta Administrator olmadığı için kapatılamadı.")

    # Each image is its own request. A missing boost entitlement for a banner/splash
    # must not prevent the server icon or name from being applied.
    image_specs = (
        ("icon_asset", "icon", "Sunucu simgesi", None, "ANIMATED_ICON"),
        ("banner_asset", "banner", "Sunucu banner'ı", "BANNER", "ANIMATED_BANNER"),
        ("splash_asset", "splash", "Davet splash görseli", "INVITE_SPLASH", None),
        ("discovery_splash_asset", "discovery_splash", "Keşif splash görseli", "DISCOVERABLE", None),
    )
    for manifest_key, edit_key, label, required_feature, animated_feature in image_specs:
        # Older backups may not contain this key; do not clear the target image.
        if manifest_key not in source:
            identity_report.append(f"{label}: key missing from backup manifest" if LANGUAGE == "en" else f"{label}: yedek manifestinde alan bulunamadı")
            continue
        asset_path = source.get(manifest_key)
        raw = get_asset(archive, asset_path) if asset_path else None
        if asset_path and raw is None:
            warnings.append(f"{label} ZIP içinde bulunamadı; hedefteki mevcut görsel korunuyor.")
            identity_report.append(f"{label}: asset path '{asset_path}' is missing from ZIP" if LANGUAGE == "en" else f"{label}: '{asset_path}' yolu ZIP içinde bulunamadı")
            continue
        if raw is None:
            warnings.append(f"Kaynak yedekte {label.lower()} bulunmuyor; hedefteki mevcut görsel değiştirilmedi.")
            identity_report.append(f"{label}: no source asset was captured" if LANGUAGE == "en" else f"{label}: kaynak yedekte görsel bulunamadı")
            continue

        ext = Path(str(asset_path)).suffix.lower()
        if required_feature and required_feature not in target_features:
            warnings.append(
                f"{label} uygulanamadı: hedef sunucuda gerekli {required_feature} özelliği/boost yetkisi yok. "
                "Discord bu görseli bu hedef sunucuya yüklemeye izin vermiyor."
            )
            identity_report.append(f"{label}: skipped; target lacks {required_feature}" if LANGUAGE == "en" else f"{label}: atlandı; hedefte {required_feature} özelliği yok")
            continue

        # Guild icon/banner endpoints accept PNG/JPEG (and GIF only with the
        # corresponding animated feature). Never label GIF bytes as .png.
        if ext == ".gif" and (animated_feature is None or animated_feature not in target_features):
            try:
                raw = await asyncio.to_thread(first_frame_png, raw)
                if animated_feature:
                    warnings.append(f"{label}: hedefte {animated_feature} özelliği olmadığı için animasyon ilk kare PNG olarak yüklenecek.")
                else:
                    warnings.append(f"{label}: Discord bu görsel türünde animasyon desteklemediği için ilk kare PNG olarak yüklenecek.")
            except Exception as exc:
                warnings.append(f"{label} statik PNG'ye dönüştürülemedi: {type(exc).__name__}: {exc}")
                continue
        elif ext not in {".png", ".jpg", ".jpeg"}:
            try:
                raw = await asyncio.to_thread(first_frame_png, raw)
            except Exception as exc:
                warnings.append(f"{label} Discord uyumlu PNG'ye dönüştürülemedi: {type(exc).__name__}: {exc}")
                continue

        applied = await apply_guild_image(target, edit_key, raw, label, warnings)
        identity_report.append(
            f"{label}: {'APPLIED' if applied else 'FAILED'} from {asset_path}"
            if LANGUAGE == "en" else
            f"{label}: {'UYGULANDI' if applied else 'BAŞARISIZ'} ({asset_path})"
        )

    report_path = Path.cwd() / "ServerIdentityReport.txt"
    report_path.write_text(localize_text("\n".join(identity_report) + "\n"), encoding="utf-8")
    print(f"Sunucu kimliği aktarım raporu: {report_path.resolve()}")

    if source.get("membership_screening_enabled"):
        warnings.append(
            "Membership Screening kaynakta açık. Discord'un güncel API belgelerinde bu formun metin/kurallarını okuma-yazma alanları yayımlanmıyor; "
            "yalnızca açık olma bilgisi yedeklendi. Hedefte formu Discord ayarlarından elle kontrol edin."
        )

    source_nsfw = source.get("nsfw_level")
    target_nsfw = getattr(target, "nsfw_level", None)
    if source_nsfw is not None and target_nsfw is not None and int(source_nsfw) != int(enum_value(target_nsfw)):
        warnings.append("Sunucu yaş/içerik uygunluğu (NSFW level) desteklenen bot düzenleme alanlarında değiştirilemiyor; hedefte elle kontrol edin.")

    source_mfa = int(source.get("mfa_level", 0) or 0)
    target_mfa = int(enum_value(getattr(target, "mfa_level", 0)) or 0)
    if source_mfa != target_mfa:
        warnings.append("Yönetici MFA zorunluluğu bot tarafından değiştirilemez; hedef sunucunun sahibi Güvenlik ayarlarından kontrol etmeli.")

    source_features = set(source.get("guild_features", []))
    nonportable = sorted(
        feature for feature in source_features - target_features
        if feature not in {"COMMUNITY", "WELCOME_SCREEN_ENABLED", "AUTO_MODERATION", "BANNER", "INVITE_SPLASH", "ANIMATED_ICON", "ANIMATED_BANNER", "DISCOVERABLE"}
    )
    if nonportable:
        warnings.append("Kaynakta bulunup hedefte bulunmayan Discord/boost/hesap özellikleri otomatik açılamadı: " + ", ".join(nonportable))

    return target


async def restore_backup(
    target: discord.Guild, backup_path: Path, target_features_override: set[str] | None = None
) -> None:
    manifest, archive = read_backup(backup_path)
    warnings: list[str] = LocalizedWarnings()
    try:
        source = manifest["source_guild"]
        source_guild_id = str(source["id"])
        print(f"\nKaynak sunucu: {source['name']}")
        print(f"Hedef sunucu:  {target.name}")
        print("\nTEMİZLEYEREK GERİ YÜKLEME MODU")
        print("Onay verirsen hedef sunucudaki bütün mevcut kategoriler, metin/ses/forum/stage kanalları")
        print("ve botun yönetebildiği normal roller ile mevcut AutoMod kuralları silinir; ardından kaynak yedek yüklenir.")
        print("@everyone, botun kendi rol(ler)i ve Discord/entegrasyon tarafından yönetilen roller korunur.")
        print("Sunucu güvenlik ayarları, AutoMod, Community, onboarding ve hoş geldin ekranı yedekten mümkün olduğu ölçüde yeniden uygulanır.")
        print("MFA zorunluluğu ve geçici raid/incident kilitlemeleri otomatik değiştirilemez; raporda ayrıca belirtilir.")
        print("Sunucu üyeleri silinmez; ancak silinen hedef kanallarındaki eski mesajlar da kaybolur.")
        print("Hedef sunucudaki mevcut mesaj geçmişi bu araçla yedeklenmez. Emojiler/çıkartmalar korunur.")

        role_rows = list(manifest.get("roles", []))
        if role_rows and all("order" in row for row in role_rows):
            role_rows.sort(key=lambda row: int(row["order"]))
        else:
            role_rows.sort(key=lambda row: (int(row.get("position", 0)), -int(row["id"])))
        creation_rows = list(reversed(role_rows))
        current_backup_hash = backup_sha256(backup_path)
        checkpoint = load_restore_checkpoint(target.id)
        resume_restore = False
        user_requested_new = False

        # Reuse the exact paused ZIP when option 3 generated a fresh ZIP on restart.
        if checkpoint and str(checkpoint.get("target_guild_id")) == str(target.id) and str(checkpoint.get("source_guild_id")) == source_guild_id:
            saved_backup = Path(str(checkpoint.get("backup_path", ""))).expanduser()
            saved_hash = str(checkpoint.get("backup_sha256", ""))
            if checkpoint.get("phase") in {"roles", "roles_complete"}:
                if saved_hash and saved_hash != current_backup_hash and saved_backup.exists():
                    prompt = (
                        f"A paused restore used a different ZIP. Type {RESUME_COMMAND} to continue with the previous ZIP, or {NEW_COMMAND} to start over with the current ZIP: "
                        if LANGUAGE == "en" else
                        f"Önceki yarım işlem farklı bir ZIP kullanıyordu. Eski ZIP ile devam etmek için {RESUME_COMMAND}, mevcut ZIP ile yeni işlem için {NEW_COMMAND} yaz: "
                    )
                    answer = (await console_input(prompt)).strip().upper()
                    if answer == RESUME_COMMAND:
                        archive.close()
                        backup_path = saved_backup.resolve()
                        manifest, archive = read_backup(backup_path)
                        source = manifest["source_guild"]
                        source_guild_id = str(source["id"])
                        role_rows = list(manifest.get("roles", []))
                        if role_rows and all("order" in row for row in role_rows):
                            role_rows.sort(key=lambda row: int(row["order"]))
                        else:
                            role_rows.sort(key=lambda row: (int(row.get("position", 0)), -int(row["id"])))
                        creation_rows = list(reversed(role_rows))
                        current_backup_hash = backup_sha256(backup_path)
                        resume_restore = current_backup_hash == saved_hash
                elif saved_hash == current_backup_hash:
                    prompt = (
                        f"An interrupted restore was found. Type {RESUME_COMMAND} to continue, or {NEW_COMMAND} to clean the target and start over: "
                        if LANGUAGE == "en" else
                        f"Yarım kalmış geri yükleme bulundu. Kaldığı yerden devam etmek için {RESUME_COMMAND}, hedefi yeniden temizlemek için {NEW_COMMAND} yaz: "
                    )
                    answer = (await console_input(prompt)).strip().upper()
                    resume_restore = answer == RESUME_COMMAND
                if not resume_restore:
                    delete_restore_checkpoint(target.id)
                    checkpoint = None
                    user_requested_new = True
            else:
                print("Önceki işlem kanal/rol temizliği sırasında kesilmiş. Güvenli olması için temizleme tekrar kontrol edilecek.")
                delete_restore_checkpoint(target.id)
                checkpoint = None
                user_requested_new = True
        elif checkpoint:
            print("Bu hedef sunucu için başka bir kaynak ZIP'e ait eski bir devam kaydı bulundu; yeni işlem onaylanırsa değiştirilecek.")
            user_requested_new = True

        # Recover a partial restore made by versions before checkpoint support.
        if not resume_restore and checkpoint is None and not user_requested_new:
            legacy_checkpoint = await detect_legacy_partial_role_restore(
                target, role_rows, backup_path, source_guild_id
            )
            if legacy_checkpoint is not None:
                prompt = (
                    f"Found {len(legacy_checkpoint['role_map'])}/{len(role_rows)} source roles on the target and no channels. Type {RESUME_COMMAND} to continue the interrupted restore, or {NEW_COMMAND} to start over: "
                    if LANGUAGE == "en" else
                    f"Hedefte kaynakla eşleşen {len(legacy_checkpoint['role_map'])}/{len(role_rows)} rol bulundu ve kanal yok. Eski yarım işlemden devam etmek için {RESUME_COMMAND}, baştan başlamak için {NEW_COMMAND} yaz: "
                )
                answer = (await console_input(prompt)).strip().upper()
                if answer == RESUME_COMMAND:
                    checkpoint = legacy_checkpoint
                    resume_restore = True
                    await save_restore_checkpoint(checkpoint)

        role_map: dict[str, discord.Role] = {source_guild_id: target.default_role}
        if resume_restore and checkpoint is not None:
            print(
                "\nResuming the interrupted restore; the target will not be deleted again." if LANGUAGE == "en"
                else "\nYarım kalan işlem devam ettiriliyor; hedef yeniden silinmeyecek.", flush=True
            )
            fresh_roles_for_resume = await await_with_progress(target.fetch_roles(), "devam kaydı rollerini yükleme")
            fresh_by_id_for_resume = {str(role.id): role for role in fresh_roles_for_resume}
            for source_role_id, target_role_id in checkpoint.get("role_map", {}).items():
                mapped = fresh_by_id_for_resume.get(str(target_role_id))
                if mapped is not None:
                    role_map[str(source_role_id)] = mapped
            checkpoint["role_map"] = {
                source_id: str(role.id)
                for source_id, role in role_map.items()
                if source_id != source_guild_id
            }
            checkpoint["known_target_role_ids"] = [str(role.id) for role in fresh_roles_for_resume]
            if checkpoint.get("phase") == "roles_complete" and len(role_map) - 1 < len(role_rows):
                checkpoint["phase"] = "roles"
            checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
            await save_restore_checkpoint(checkpoint)
        else:
            cleanup_channels, cleanup_roles, preserved_roles, cleanup_automod = await inspect_target_cleanup(target)
            print(f"\nSilinecek mevcut kanal/kategori: {len(cleanup_channels)}")
            print(f"Silinecek mevcut normal rol: {len(cleanup_roles)}")
            print(f"Silinecek mevcut AutoMod kuralı: {len(cleanup_automod)}")
            for note in preserved_roles:
                print("Korunacak: " + note)
            if source.get("community_enabled") and "COMMUNITY" not in target.features:
                if target.me is None or not target.me.guild_permissions.administrator:
                    print("ÖNEMLİ: Botta Administrator yok. Kaynak Community sunucunun Community/Onboarding ayarları hedefte açılamayacak.")
                elif not source.get("rules_channel_id") or not source.get("public_updates_channel_id"):
                    print("ÖNEMLİ: Kaynak sunucunun Community kanal referansları eksik; Community ayarları tam aktarılamayabilir.")
            if manifest.get("skipped_managed_roles"):
                print("Kaynakta Discord/entegrasyon tarafından yönetilen ve kopyalanamayan roller: " + ", ".join(manifest["skipped_managed_roles"]))

            confirmation = (await console_input(
                "UYARI: Bu işlem hedef sunucunun mevcut yapısını değiştirir. "
                "Devam etmek için tam olarak SIL VE YUKLE yaz: "
            )).strip().upper()
            if confirmation != RESTORE_CONFIRMATION:
                print("İşlem iptal edildi. Hedef sunucuda hiçbir değişiklik yapılmadı.")
                return

            active_limit = active_role_rate_limit(target.id)
            if active_limit is not None:
                delay, state = active_limit
                resume_at = datetime.fromtimestamp(float(state["reset_at_epoch"])).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
                raise RuntimeError(
                    (f"The target server's role-creation rate-limit bucket is exhausted. Estimated time remaining: {delay/3600:.2f} hours; reset: {resume_at}. The target was not modified. Try again after the reset.")
                    if LANGUAGE == "en" else
                    (f"Hedef sunucunun rol oluşturma rate-limit kovası dolu. Tahmini kalan süre: {delay/3600:.2f} saat; sıfırlanma: {resume_at}. Hedefi silmedim. Süre dolunca tekrar deneyin.")
                )

            print("\nGüvenlik için hedef sunucunun mevcut yapısı önce ZIP olarak yedekleniyor...")
            target_pre_backup = await make_backup(target)
            print(f"Hedef sunucunun önceki yedeği: {target_pre_backup.resolve()}")
            checkpoint = {
                "version": 1,
                "target_guild_id": str(target.id),
                "source_guild_id": source_guild_id,
                "backup_path": str(backup_path.resolve()),
                "backup_sha256": current_backup_hash,
                "target_pre_backup": str(target_pre_backup.resolve()),
                "phase": "cleanup_in_progress",
                "role_map": {},
                "known_target_role_ids": [],
                "pending_source_role_id": None,
                "pending_before_role_ids": [],
                "legacy_recovered": False,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            await save_restore_checkpoint(checkpoint)
            deleted_channels, deleted_roles, deleted_automod = await clean_target_structure(
                target, cleanup_channels, cleanup_roles, cleanup_automod, warnings
            )
            print(f"Silinen eski kanal/kategori: {deleted_channels}/{len(cleanup_channels)}")
            print(f"Silinen eski normal rol: {deleted_roles}/{len(cleanup_roles)}")
            print(f"Silinen eski AutoMod kuralı: {deleted_automod}/{len(cleanup_automod)}", flush=True)

            if deleted_channels != len(cleanup_channels) or deleted_roles != len(cleanup_roles):
                checkpoint["phase"] = "cleanup_incomplete"
                checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
                await save_restore_checkpoint(checkpoint)
                cleanup_details = [
                    item for item in warnings
                    if "Eski kanal silinemedi" in item or "Eski rol silinemedi" in item
                ]
                detail_block = (
                    "\nSilme hatalarının ayrıntısı:\n" + "\n".join(cleanup_details[-10:])
                    if cleanup_details else ""
                )
                raise RuntimeError(
                    "Hedef temizliği tamamlanamadı; kaynak yapısı yüklenmeyecek. "
                    f"Kanallar: {deleted_channels}/{len(cleanup_channels)}, "
                    f"roller: {deleted_roles}/{len(cleanup_roles)}. "
                    "Hedefin önceki yapısına ait otomatik ZIP yedeği oluşturulmuştu; "
                    "silme hataları yukarıda ve hata raporunda gösterildi."
                    + detail_block
                )
            checkpoint["phase"] = "roles"
            checkpoint["known_target_role_ids"] = [str(role.id) for role in await target.fetch_roles()]
            checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
            await save_restore_checkpoint(checkpoint)

        print("\n1/8: @everyone izinleri uygulanıyor...", flush=True)
        try:
            await await_with_progress(target.default_role.edit(
                permissions=discord.Permissions(int(source.get("everyone_permissions", 0))),
                reason=AUDIT_REASON,
            ), "@everyone izinlerini uygulama")
        except (discord.Forbidden, discord.HTTPException) as exc:
            warnings.append(f"@everyone izinleri uygulanamadı: {type(exc).__name__}: {exc}")

        print(f"\n2/8: Kaynak rolleri silinip yeniden oluşturuluyor ({len(role_rows)} rol)...", flush=True)
        # Restore previously created role IDs from the durable checkpoint.
        current_roles = await await_with_progress(target.fetch_roles(), "mevcut hedef rollerini eşleştirme")
        current_roles_by_id = {str(role.id): role for role in current_roles}
        for source_role_id, target_role_id in checkpoint.get("role_map", {}).items():
            mapped_role = current_roles_by_id.get(str(target_role_id))
            if mapped_role is not None:
                role_map[str(source_role_id)] = mapped_role

        # A process may stop after Discord accepted POST /roles but before Python
        # saved the returned Role. Reconcile that pending request before retrying it.
        pending_source_id = checkpoint.get("pending_source_role_id")
        if pending_source_id and str(pending_source_id) not in role_map:
            pending_row = next((r for r in creation_rows if str(r["id"]) == str(pending_source_id)), None)
            if pending_row is not None:
                await reconcile_pending_role(target, checkpoint, pending_row, role_map)

        if checkpoint.get("phase") != "roles_complete":
            for role_index, row in enumerate(creation_rows, start=1):
                source_role_id = str(row["id"])
                if source_role_id in role_map:
                    continue
                await progress_item(role_index, len(creation_rows), f"rol oluşturuluyor: {row['name']}", every=5)

                blocked = active_role_rate_limit(target.id)
                if blocked is not None:
                    delay, state = blocked
                    checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
                    await save_restore_checkpoint(checkpoint)
                    resume_at = datetime.fromtimestamp(float(state["reset_at_epoch"])).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
                    raise RuntimeError(
                        (f"The role-creation rate-limit bucket is exhausted. No request was sent for '{row['name']}'. Estimated time remaining: {delay/3600:.2f} hours; reset: {resume_at}. Progress saved to {_checkpoint_file(target.id).resolve()}. Run again with the same ZIP and target, then choose {RESUME_COMMAND}.")
                        if LANGUAGE == "en" else
                        (f"Discord rol oluşturma limitini doldurdu. '{row['name']}' rolüne henüz istek gönderilmedi. Tahmini kalan süre: {delay/3600:.2f} saat; sıfırlanma: {resume_at}. İlerleme kaydedildi: {_checkpoint_file(target.id).resolve()}. Aynı ZIP ve hedef sunucuyla yeniden çalıştırıp {RESUME_COMMAND} seçin.")
                    )

                kwargs = {
                    "name": row["name"],
                    "permissions": discord.Permissions(int(row.get("permissions", 0))),
                    "colour": discord.Colour(int(row.get("colour", 0))),
                    "hoist": bool(row.get("hoist", False)),
                    "mentionable": bool(row.get("mentionable", False)),
                    "reason": AUDIT_REASON,
                }
                target_features = {str(feature).upper() for feature in getattr(target, "features", ())}
                has_enhanced_role_colors = "ENHANCED_ROLE_COLORS" in target_features
                has_role_icons = "ROLE_ICONS" in target_features
                has_advanced_colors = row.get("secondary_colour") is not None or row.get("tertiary_colour") is not None
                if has_advanced_colors:
                    if has_enhanced_role_colors:
                        if row.get("secondary_colour") is not None:
                            kwargs["secondary_colour"] = discord.Colour(int(row["secondary_colour"]))
                        if row.get("tertiary_colour") is not None:
                            kwargs["tertiary_colour"] = discord.Colour(int(row["tertiary_colour"]))
                    else:
                        warnings.append(
                            (f"Target guild lacks ENHANCED_ROLE_COLORS; advanced/gradient colors were skipped for role '{row['name']}'. The primary color and permissions are retained."
                             if LANGUAGE == "en" else
                             f"Hedef sunucuda ENHANCED_ROLE_COLORS özelliği bulunmadığından '{row['name']}' rolünün gelişmiş/gradient renkleri atlandı. Ana renk ve izinler korunuyor.")
                        )
                icon_bytes = get_asset(archive, row.get("icon_asset"))
                role_display_icon = icon_bytes if icon_bytes else row.get("unicode_emoji")
                if role_display_icon is not None:
                    if has_role_icons:
                        kwargs["display_icon"] = role_display_icon
                    else:
                        warnings.append(
                            (f"Target guild lacks ROLE_ICONS; the role icon/emoji was skipped for '{row['name']}'."
                             if LANGUAGE == "en" else
                             f"Hedef sunucuda ROLE_ICONS özelliği bulunmadığından '{row['name']}' rolünün simgesi/emoji işareti atlandı.")
                        )

                # Journal the in-flight role before making the request. If the API
                # accepts it but the process exits while the bucket is refreshing,
                # the next run can identify the role instead of creating a duplicate.
                checkpoint["pending_source_role_id"] = source_role_id
                checkpoint["pending_before_role_ids"] = list(checkpoint.get("known_target_role_ids", []))
                checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
                await save_restore_checkpoint(checkpoint)
                try:
                    role = await await_with_progress(target.create_role(**kwargs), f"rol oluşturma: {row['name']}")
                except discord.RateLimited as exc:
                    recovered = await reconcile_pending_role(target, checkpoint, row, role_map)
                    if not recovered:
                        await save_restore_checkpoint(checkpoint)
                    retry_after = float(getattr(exc, "retry_after", 0.0) or 0.0)
                    raise RuntimeError(
                        (f"Discord stopped the role-creation request because of a rate limit ({retry_after:.1f} seconds). If '{row['name']}' was created server-side, the resume journal will not create it again. Journal: {_checkpoint_file(target.id).resolve()}")
                        if LANGUAGE == "en" else
                        (f"Discord rol oluşturma isteğini rate-limit nedeniyle durdurdu ({retry_after:.1f} saniye). '{row['name']}' rolü sunucuda oluşmuşsa devam kaydı bunu yeniden oluşturmayacak. Devam dosyası: {_checkpoint_file(target.id).resolve()}")
                    ) from exc
                except discord.Forbidden as exc:
                    await save_restore_checkpoint(checkpoint)
                    raise RuntimeError(
                        (f"Discord rejected role '{row['name']}' with 403 Forbidden. Check the bot's Manage Roles permission and role hierarchy. No second POST was sent. Journal: {_checkpoint_file(target.id).resolve()}")
                        if LANGUAGE == "en" else
                        (f"Discord '{row['name']}' rolünü 403 Forbidden ile reddetti. Rol oluşturma iznini ve botun rol hiyerarşisini kontrol edin. İkinci POST gönderilmedi. Devam dosyası: {_checkpoint_file(target.id).resolve()}")
                    ) from exc
                except (discord.HTTPException, TypeError, ValueError) as exc:
                    await save_restore_checkpoint(checkpoint)
                    raise RuntimeError(
                        (f"Could not create role '{row['name']}': {type(exc).__name__}: {exc}. The resume journal can be used with the same ZIP and target.")
                        if LANGUAGE == "en" else
                        (f"'{row['name']}' rolü oluşturulamadı: {type(exc).__name__}: {exc}. Aynı ZIP ve hedefle devam kaydı kullanılabilir.")
                    ) from exc

                role_map[source_role_id] = role
                checkpoint.setdefault("role_map", {})[source_role_id] = str(role.id)
                known_ids = {str(x) for x in checkpoint.get("known_target_role_ids", [])}
                known_ids.add(str(role.id))
                checkpoint["known_target_role_ids"] = sorted(known_ids, key=int)
                checkpoint["pending_source_role_id"] = None
                checkpoint["pending_before_role_ids"] = []
                checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
                await save_restore_checkpoint(checkpoint)

                # A 200 response can consume the final token. Record the created role,
                # then pause before the next POST rather than letting discord.py sleep
                # for hours or silently wiping the target on a manual restart.
                blocked = active_role_rate_limit(target.id)
                remaining_uncreated = any(str(r["id"]) not in role_map for r in creation_rows)
                if blocked is not None and remaining_uncreated:
                    delay, state = blocked
                    resume_at = datetime.fromtimestamp(float(state["reset_at_epoch"])).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
                    raise RuntimeError(
                        (f"Role '{row['name']}' was created successfully and progress was saved. The next role is paused by Discord's rate-limit bucket. Estimated time remaining: {delay/3600:.2f} hours; reset: {resume_at}. Journal: {_checkpoint_file(target.id).resolve()}. After the reset, run with the same ZIP and target and choose {RESUME_COMMAND}; the target will not be deleted again.")
                        if LANGUAGE == "en" else
                        (f"'{row['name']}' rolü başarıyla oluşturuldu ve ilerleme kaydedildi. Sonraki rol Discord rate-limit kovası nedeniyle bekletildi. Tahmini kalan süre: {delay/3600:.2f} saat; sıfırlanma: {resume_at}. Devam dosyası: {_checkpoint_file(target.id).resolve()}. Süre dolunca aynı ZIP ve hedefle {RESUME_COMMAND} seçin; hedef yeniden silinmeyecek.")
                    )

        checkpoint["phase"] = "roles_complete"
        checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
        await save_restore_checkpoint(checkpoint)

        if role_map:
            me = target.me
            if me is not None:
                mapped_roles = [role_map[str(row["id"])] for row in role_rows if str(row["id"]) in role_map]
                try:
                    print("Rol listesi yenileniyor ve hiyerarşi hesaplanıyor...", flush=True)
                    fresh_roles = await await_with_progress(target.fetch_roles(), "rol listesini yenileme")
                    fresh_by_id = {role.id: role for role in fresh_roles}
                    for source_id, target_role in list(role_map.items()):
                        if target_role.id in fresh_by_id:
                            role_map[source_id] = fresh_by_id[target_role.id]
                    mapped_roles = [role_map[str(row["id"])] for row in role_rows if str(row["id"]) in role_map]
                    # Re-fetch the bot member too; use native Role comparisons so
                    # equal numeric positions cannot select the wrong top role.
                    fresh_me = await await_with_progress(target.fetch_member(me.id), "bot üyesini yeniden okuma")
                    bot_role_ids = {role.id for role in fresh_me.roles}
                    bot_roles = [role for role in fresh_roles if role.id in bot_role_ids]
                    bot_top_role = max(bot_roles, default=fresh_me.top_role)
                    copied_role_ids = {role.id for role in mapped_roles}
                    bot_role_ids = {role.id for role in fresh_me.roles}
                    # Match the previously proven restore strategy: assign copied roles
                    # consecutive positions from bottom to top. The source rows are
                    # already in authoritative bottom-to-top order. Discord shifts other
                    # roles as needed; we never include protected bot/managed roles in
                    # the edit payload.
                    max_manageable = max(0, bot_top_role.position - 1)
                    positions = {
                        role: index
                        for index, role in enumerate(mapped_roles, start=1)
                        if index <= max_manageable
                    }
                    if len(mapped_roles) > max_manageable:
                        warnings.append(
                            f"Rol sıralaması eksik kalabilir: botun en yüksek rolünün altında {max_manageable} konum var, "
                            f"ancak {len(mapped_roles)} kaynak rolü geri yüklendi. Bot rolünü hedefte en üste taşıyın."
                        )
                    if positions:
                        await await_with_progress(target.edit_role_positions(positions=positions, reason=AUDIT_REASON), "rol sıralamasını uygulama")

                    # Always fetch and verify the final hierarchy, including the
                    # no-free-position fallback. Update role_map to fresh role objects
                    # before channel overwrites/AutoMod/member roles are restored.
                    fresh_roles = await await_with_progress(target.fetch_roles(), "son rol sıralamasını doğrulama")
                    fresh_by_id = {role.id: role for role in fresh_roles}
                    for source_id, target_role in list(role_map.items()):
                        if target_role.id in fresh_by_id:
                            role_map[source_id] = fresh_by_id[target_role.id]
                    expected = [role_map[str(row["id"])] for row in role_rows if str(row["id"]) in role_map]
                    actual = sorted(expected)
                    if [r.id for r in actual] != [r.id for r in expected]:
                        mismatch = next(
                            (i for i, (wanted, got) in enumerate(zip(expected, actual)) if wanted.id != got.id),
                            0,
                        )
                        wanted_name = expected[mismatch].name if expected else "?"
                        got_name = actual[mismatch].name if actual else "?"
                        warnings.append(
                            "Rol sıralaması Discord doğrulamasında kaynak sırasından farklı: "
                            f"{mismatch + 1}. sırada '{wanted_name}' beklenirken '{got_name}' bulundu. "
                            "Hedefte korunan Discord/bot rolleri veya taşınamayan roller etkiliyor olabilir."
                        )
                    elif mapped_roles and not positions:
                        print("Rol sırası, Discord'un eşit pozisyon karşılaştırmasıyla doğrulandı.")

                    # Always leave a human-readable audit trail; this makes it clear
                    # whether order differs because Discord-protected roles occupy slots.
                    expected_names = [role.name for role in expected]
                    actual_names = [role.name for role in actual]
                    full_target_order = sorted(fresh_roles, reverse=True)
                    report_lines = [
                        ("ROLE ORDER VERIFICATION" if LANGUAGE == "en" else "ROL SIRASI KONTROL RAPORU"),
                        f"Created: {datetime.now().isoformat(timespec='seconds')}",
                        "",
                        ("SOURCE ORDER (top -> bottom):" if LANGUAGE == "en" else "KAYNAK SIRASI (üstten alta):"),
                        *[f"{i:02d}. {name}" for i, name in enumerate(reversed(expected_names), 1)],
                        "",
                        ("TARGET ORDER (top -> bottom):" if LANGUAGE == "en" else "HEDEF SIRASI (üstten alta):"),
                        *[f"{i:02d}. {name}" for i, name in enumerate(reversed(actual_names), 1)],
                        "",
                        ("FULL TARGET ORDER (protected roles included):" if LANGUAGE == "en" else "HEDEFTEKİ TÜM ROLLER (korunanlar dahil):"),
                        *[
                            f"{i:02d}. {role.name} [{role.position}]"
                            + (" [MANAGED]" if role.managed else "")
                            + (" [BOT ROLE]" if role.id in bot_role_ids else "")
                            for i, role in enumerate(full_target_order, 1)
                        ],
                        "",
                        f"MATCH: {'YES' if [r.id for r in actual] == [r.id for r in expected] else 'NO'}" if LANGUAGE == "en" else f"EŞLEŞME: {'EVET' if [r.id for r in actual] == [r.id for r in expected] else 'HAYIR'}",
                        "Note: Discord-managed roles and the bot's protected roles cannot be recreated or deleted.",
                    ]
                    order_report = Path.cwd() / "RoleOrderReport.txt"
                    order_report.write_text(localize_text("\n".join(report_lines) + "\n"), encoding="utf-8")
                    print(f"Rol sıralama raporu: {order_report.resolve()}")
                except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
                    warnings.append(f"Rol sıralaması doğrulanamadı: {type(exc).__name__}: {exc}")

        # Restore custom emojis before forum channels so forum-tag and default-reaction
        # references can be remapped to the new destination emoji IDs.
        emoji_map: dict[str, discord.Emoji] = {}
        emoji_rows = manifest.get("emojis", [])
        print(f"\n3/8: Emojiler yükleniyor ({len(emoji_rows)} kayıt)...", flush=True)
        for emoji_index, row in enumerate(emoji_rows, start=1):
            await progress_item(emoji_index, len(emoji_rows), f"emoji: {row.get('name', '?')}", every=5)
            raw = get_asset(archive, row.get("asset"))
            if not raw:
                continue
            existing_emoji = next((emoji for emoji in target.emojis if emoji.name == row["name"]), None)
            if existing_emoji is not None:
                emoji_map[str(row["id"])] = existing_emoji
                continue
            source_allowed_roles = [str(rid) for rid in row.get("roles", [])]
            missing_allowed_roles = [rid for rid in source_allowed_roles if rid not in role_map]
            if missing_allowed_roles:
                warnings.append(f"Emoji atlandı; kısıtlı kullanım rollerinden bazıları eşleştirilemedi: {row['name']}")
                continue
            allowed_roles = [role_map[rid] for rid in source_allowed_roles if rid != source_guild_id]
            try:
                created_emoji = await await_with_progress(target.create_custom_emoji(name=row["name"], image=raw, roles=allowed_roles, reason=AUDIT_REASON), f"emoji oluşturma: {row['name']}")
                emoji_map[str(row["id"])] = created_emoji
            except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
                warnings.append(f"Emoji oluşturulamadı ({row['name']}): {type(exc).__name__}: {exc}")

        print("\n4/8: Kanal/kategori ve kanal izinleri yükleniyor...", flush=True)
        channel_map = await restore_channels(
            target,
            manifest.get("channels", []),
            role_map,
            source_guild_id,
            warnings,
            emoji_map,
        )

        print("\n5/8: Üye rol atamaları yükleniyor...", flush=True)
        restored_members = await restore_member_roles(
            target,
            manifest.get("member_roles", []),
            role_map,
            warnings,
        )
        print(f"Üye rol atamaları uygulandı: {restored_members}/{len(manifest.get('member_roles', []))}", flush=True)

        # Restore server identity/settings after channels exist, but isolate each
        # update so an unsupported field cannot cancel the server name or images.
        print("\n6/8: Sunucu adı, görselleri ve ayarları yükleniyor...", flush=True)
        target = await restore_guild_settings(
            target, source, archive, channel_map, warnings, target_features_override
        )

        # Restore native Discord moderation/community configuration after channels and roles exist.
        print("\n7/8: AutoMod, Community ve karşılama ayarları yükleniyor...", flush=True)
        restored_automod = await restore_automod_rules(
            target,
            manifest.get("automod_rules", []),
            role_map,
            channel_map,
            warnings,
        )
        if manifest.get("automod_rules"):
            print(f"AutoMod kuralları uygulandı: {restored_automod}/{len(manifest.get('automod_rules', []))}")

        await restore_welcome_screen(
            target,
            manifest.get("welcome_screen"),
            channel_map,
            emoji_map,
            warnings,
        )
        await restore_onboarding(
            target,
            manifest.get("onboarding"),
            role_map,
            channel_map,
            emoji_map,
            warnings,
        )

        print("\n8/8: Bot kurulum merkezi ve çıkartmalar hazırlanıyor...", flush=True)
        bot_list_path, bot_html_path = write_bot_install_center(
            manifest.get("bots", []), target.id, target.name
        )
        print(f"Bot davet ve panel kontrol listesi: {bot_list_path.resolve()}")
        print(f"Tıklanabilir bot kurulum sayfası: {bot_html_path.resolve()}")
        try:
            if bot_html_path.exists():
                webbrowser.open(bot_html_path.resolve().as_uri())
        except Exception as exc:
            warnings.append(f"Bot kurulum sayfası otomatik açılamadı; HTML dosyasını elle açın: {type(exc).__name__}: {exc}")

        # Raster stickers only; Lottie stickers are intentionally skipped.
        sticker_rows = manifest.get("stickers", [])
        print(f"Çıkartmalar yükleniyor ({len(sticker_rows)} kayıt)...", flush=True)
        for sticker_index, row in enumerate(sticker_rows, start=1):
            await progress_item(sticker_index, len(sticker_rows), f"çıkartma: {row.get('name', '?')}", every=5)
            raw = get_asset(archive, row.get("asset"))
            if not raw:
                continue
            if any(sticker.name == row["name"] for sticker in target.stickers):
                continue
            ext = "gif" if int(row.get("format", 1)) == 4 else "png"
            try:
                upload = discord.File(BytesIO(raw), filename=f"{safe_filename(row['name'])}.{ext}")
                await target.create_sticker(
                    name=row["name"],
                    description=(row.get("description") or "")[:100],
                    emoji=(row.get("tags") or "😀"),
                    file=upload,
                    reason=AUDIT_REASON,
                )
            except (discord.Forbidden, discord.HTTPException, TypeError, ValueError) as exc:
                warnings.append(f"Çıkartma oluşturulamadı ({row['name']}): {type(exc).__name__}: {exc}")

        print("\nGeri yükleme işlemi tamamlandı (bazı öğeler izin veya Discord sınırları nedeniyle atlanmış olabilir).")
        if warnings:
            report_path = Path.cwd() / f"RestoreReport_{safe_filename(target.name)}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
            report_path.write_text(localize_text("\n".join(f"- {item}" for item in warnings)), encoding="utf-8")
            print(f"Uyarı sayısı: {len(warnings)}")
            print(f"Ayrıntılı rapor: {report_path.resolve()}")
        else:
            print("Uyarı oluşmadı.")
        delete_restore_checkpoint(target.id)
    finally:
        archive.close()


class BackupClient(discord.Client):
    async def on_ready(self) -> None:
        print(f"\nDiscord bağlantısı kuruldu: {self.user}")
        print("Botun bulunduğu sunucular:")
        for guild in sorted(self.guilds, key=lambda g: g.name.lower()):
            print(f"  {guild.name} | ID: {guild.id}")
        print("\nNOT: İşlem yalnızca resmi Discord bot hesabı üzerinden yapılır; kullanıcı hesabı token'ı kullanma.\n")

        if getattr(self, "_cli_started", False):
            return
        self._cli_started = True
        try:
            await self.menu()
        finally:
            await self.close()

    async def menu(self) -> None:
        while True:
            print(f"\n============== DISCORD SERVER BACKUP {APP_VERSION} ==============" if LANGUAGE == "en" else f"\n============== DISCORD SUNUCU YEDEK {APP_VERSION} ==============")
            print("1) Sunucuyu ZIP olarak yedekle")
            print("2) ZIP yedeğini bu botun bulunduğu sunucuya geri yükle")
            print("3) Bir sunucuyu yedekle ve başka sunucuya kopyala")
            print("4) ZIP yedeğinden bot kurulum sayfası oluştur")
            print("5) Herkese açık sunucuları kopyalama hakkında bilgi" if LANGUAGE == "tr" else "5) Public server copying requirements")
            print("0) Çıkış")
            choice = (await console_input("Seçimin: ")).strip()
            if choice == "0":
                return
            if choice == "1":
                source = await self.select_guild("Yedeklenecek kaynak sunucu ID")
                if source is not None:
                    try:
                        try:
                            source_details = await self.fetch_guild(source.id)
                        except Exception as detail_exc:
                            print(f"Kaynak sunucu ayrıntıları yenilenemedi; önbellek kullanılacak: {type(detail_exc).__name__}: {detail_exc}")
                            source_details = source
                        await make_backup(source, source_details)
                    except Exception as exc:
                        print(f"Yedekleme başarısız: {type(exc).__name__}: {exc}")
            elif choice == "2":
                target = await self.select_guild("Yedeğin yükleneceği hedef sunucu ID")
                if target is not None:
                    raw = (await console_input("ZIP yedek dosyasının tam yolu: ")).strip().strip('"')
                    try:
                        try:
                            target_details = await self.fetch_guild(target.id)
                            target_features = set(target_details.features or target.features or [])
                        except Exception as detail_exc:
                            print(f"Hedef sunucu özellikleri yenilenemedi; önbellek kullanılacak: {type(detail_exc).__name__}: {detail_exc}")
                            target_features = set(target.features)
                        await restore_backup(target, Path(raw).expanduser().resolve(), target_features)
                    except Exception as exc:
                        print(f"Geri yükleme başarısız: {type(exc).__name__}: {exc}")
            elif choice == "3":
                source = await self.select_guild("Yedeklenecek kaynak sunucu ID")
                target = await self.select_guild("Kopyanın yükleneceği hedef sunucu ID")
                if source is not None and target is not None:
                    if source.id == target.id:
                        print("Kaynak ve hedef sunucu aynı olamaz.")
                        continue
                    try:
                        try:
                            source_details = await self.fetch_guild(source.id)
                        except Exception as detail_exc:
                            print(f"Kaynak sunucu ayrıntıları yenilenemedi; önbellek kullanılacak: {type(detail_exc).__name__}: {detail_exc}")
                            source_details = source
                        backup_path = await make_backup(source, source_details)
                        try:
                            target_details = await self.fetch_guild(target.id)
                            target_features = set(target_details.features or target.features or [])
                        except Exception as detail_exc:
                            print(f"Hedef sunucu özellikleri yenilenemedi; önbellek kullanılacak: {type(detail_exc).__name__}: {detail_exc}")
                            target_features = set(target.features)
                        await restore_backup(target, backup_path, target_features)
                    except Exception as exc:
                        print(f"Kopyalama işlemi başarısız: {type(exc).__name__}: {exc}")
            elif choice == "4":
                target = await self.select_guild("Botların kurulacağı hedef sunucu ID")
                if target is not None:
                    raw = (await console_input("ZIP yedek dosyasının tam yolu: ")).strip().strip('"')
                    archive = None
                    try:
                        manifest, archive = read_backup(Path(raw).expanduser().resolve())
                        bots = manifest.get("bots", [])
                        text_path, html_path = write_bot_install_center(bots, target.id, target.name)
                        print(f"Bulunan bot sayısı: {len(bots)}")
                        print(f"Metin listesi: {text_path.resolve()}")
                        print(f"Tıklanabilir kurulum sayfası: {html_path.resolve()}")
                        webbrowser.open(html_path.resolve().as_uri())
                        if not bots:
                            print("Yedekte bot yok. Kaynak sunucuyu Server Members Intent açıkken yeniden yedekleyin.")
                    except Exception as exc:
                        print(f"Bot kurulum sayfası oluşturulamadı: {type(exc).__name__}: {exc}")
                    finally:
                        if archive is not None:
                            archive.close()
            elif choice == "5":
                if LANGUAGE == "tr":
                    print("\nHERKESE AÇIK SUNUCU KOPYALAMA - ERİŞİM SINIRLARI")
                    print("• Sunucunun herkese açık olması, rollerini, kanal izinlerini, özel kanallarını veya AutoMod ayarlarını herkese açmaz.")
                    print("• Eksiksiz yedek için botun kaynak sunucuda bulunması ve ilgili kanalları görebilmesi gerekir.")
                    print("• Botu kaynak sunucuya yalnızca Sunucuyu Yönet yetkisi olan bir yönetici davet edebilir.")
                    print("• Alternatif: Kaynak sunucunun sahibi/yöneticisi bu araçla ZIP yedeği alıp sana iletebilir veya resmi sunucu şablonu paylaşabilir.")
                    print("• Bot kaynak sunucuda değilse bu araç Discord'dan gizli yapılandırmayı çekemez; kullanıcı hesabı token'ı/self-bot kullanılmaz.")
                    print("• Hedefte silme başlamadan önce bot izinleri, rol hiyerarşisi ve AutoMod erişimi kontrol edilir; kritik eksikte işlem durur.")
                else:
                    print("\nPUBLIC SERVER COPYING - ACCESS LIMITS")
                    print("• A public server does not expose its roles, channel overwrites, private channels, or AutoMod configuration to everyone.")
                    print("• A complete backup requires the bot to be in the source server and able to view the relevant channels.")
                    print("• Only a source-server administrator with Manage Server can authorize adding the bot.")
                    print("• Alternative: the source owner/admin can create and share a ZIP backup or an official server template.")
                    print("• If the bot is not in the source server, this tool cannot retrieve hidden configuration; user tokens/self-bots are not used.")
                    print("• Before target deletion, the tool checks permissions, role hierarchy, and AutoMod access; critical failures abort the restore.")
            else:
                print("Geçersiz seçim." if LANGUAGE == "tr" else "Invalid selection.")

    async def select_guild(self, prompt: str) -> discord.Guild | None:
        raw = (await console_input(f"{prompt}: ")).strip()
        try:
            guild_id = int(raw)
        except ValueError:
            print("Sunucu ID'si sayısal olmalı.")
            return None
        guild = self.get_guild(guild_id)
        if guild is None:
            print("Bu bot belirtilen sunucuda bulunmuyor veya sunucu önbelleğe alınmadı.")
            print("Herkese açık olması yeterli değil: Kaynak sunucu yöneticisinden botu davet etmesini veya ZIP yedeği/resmi sunucu şablonu paylaşmasını iste." if LANGUAGE == "tr" else
                  "Public visibility is not enough: ask a source-server admin to invite the bot or share a ZIP backup/official server template.")
            return None
        return guild


async def run_client_safely(client: BackupClient, token: str) -> None:
    try:
        await client.start(token)
    finally:
        # Close aiohttp/Discord HTTP resources even when login fails.
        if not client.is_closed():
            await client.close()


def main() -> None:
    log_path = configure_logging()
    print(f"Discord Server Backup / Restore {APP_VERSION}" if LANGUAGE == "en" else f"Discord Sunucu Yedekleme / Geri Yükleme {APP_VERSION}")
    print(f"discord.py sürümü: {getattr(discord, '__version__', 'bilinmiyor')}")
    print(f"Discord API tanılama kaydı: {log_path.resolve()}")
    print("Yalnızca Discord Developer Portal'da oluşturulan BOT token'ını gir.")
    print("Kullanıcı hesabının token'ını buraya girme.\n")
    raw_token = getpass.getpass(localize_text("Bot token (giriş gizlidir): "))
    # Console paste can sometimes include CR/LF or whitespace. Discord tokens
    # do not contain whitespace, so remove it before placing the value in HTTP headers.
    token = "".join(raw_token.split())
    if not token:
        print("Token girilmedi.")
        return
    if any(ord(char) < 33 or ord(char) == 127 for char in token):
        print("Token geçersiz karakter içeriyor. Developer Portal'dan yeniden kopyalayıp deneyin.")
        return

    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True
    client = BackupClient(
        intents=intents,
        max_ratelimit_timeout=MAX_RATELIMIT_TIMEOUT_SECONDS,
        http_trace=build_http_trace(),
    )
    try:
        asyncio.run(run_client_safely(client, token))
    except discord.LoginFailure:
        print("Giriş başarısız: Bot token'ı hatalı veya sıfırlanmış olabilir.")
    except discord.RateLimited as exc:
        retry_after = float(getattr(exc, "retry_after", 0.0) or 0.0)
        print(
            f"Discord API rate-limit beklemesi güvenlik sınırını aştı ({retry_after:.1f} saniye). "
            "İşlem durduruldu; hedef sunucuda kısmi geri yükleme olabilir. "
            "discord_api_debug.log dosyasındaki ilgili satırları kontrol edin."
        )
    except KeyboardInterrupt:
        print("\nProgram kapatıldı.")
    except Exception as exc:
        print(f"Program hatası: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
