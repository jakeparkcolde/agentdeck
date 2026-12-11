"""로컬 로그에서 LLM 사용량을 집계한다.

- Claude Code: ~/.claude/projects/**/*.jsonl 의 assistant 메시지 usage
- Codex:       ~/.codex/sessions/**/*.jsonl 의 token_count 이벤트 (rate_limits 포함)
- Claude 한도: statusline 래퍼가 저장한 스냅샷(~/.cache/d200/claude_status.json)이 있으면 사용
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import config

HOME = os.path.expanduser("~")
CLAUDE_GLOB = f"{HOME}/.claude/projects/**/*.jsonl"
CODEX_GLOB = f"{HOME}/.codex/sessions/**/*.jsonl"
CLAUDE_STATUS = f"{HOME}/.cache/d200/claude_status.json"
CLAUDE_LIVE_STATUS = f"{HOME}/.cache/d200/claude_oauth_usage.json"
BLOCK = timedelta(hours=5)
LOOKBACK_DAYS = 8


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


@dataclass
class Window:
    used_percent: float | None = None
    resets_at: datetime | None = None


@dataclass
class ModelWindow:
    """공급자가 따로 제한하는 모델군의 한도 창."""

    name: str
    window: Window
    window_minutes: int | None = None


@dataclass
class ClaudeUsage:
    today_tokens: int = 0  # input + cache_creation + output (cache_read 제외)
    today_output: int = 0
    today_cache_read: int = 0
    today_messages: int = 0
    today_sessions: int = 0
    week_tokens: int = 0
    block_tokens: int = 0  # 현재 5시간 블록
    block_end: datetime | None = None
    by_model: dict[str, int] = field(default_factory=dict)
    five_hour: Window = field(default_factory=Window)  # statusline 스냅샷 있을 때만
    seven_day: Window = field(default_factory=Window)
    model_limits: list[ModelWindow] = field(default_factory=list)


@dataclass
class CodexUsage:
    today_tokens: int = 0
    week_tokens: int = 0
    primary: Window = field(default_factory=Window)
    secondary: Window = field(default_factory=Window)
    primary_window_min: int | None = None
    model_limits: list[ModelWindow] = field(default_factory=list)
    credits: str | None = None
    updated: datetime | None = None


# 파일별 파싱 결과 캐시: path -> (mtime, size, records)
_cache: dict[str, tuple[float, int, list]] = {}
_remote_claude_cache: dict[str, tuple[float, dict | None]] = {}
_claude_live_cache: tuple[float, ClaudeUsage] | None = None
_codex_live_cache: tuple[float, CodexUsage] | None = None
LIVE_CACHE_SEC = 15 * 60
LIVE_REFRESH_SEC = 5 * 60
_claude_live_retry_at = 0.0


def _recent_files(pattern: str) -> list[str]:
    cutoff = time.time() - LOOKBACK_DAYS * 86400
    return [f for f in glob.glob(pattern, recursive=True) if os.path.getmtime(f) >= cutoff]


def _parse_cached(path: str, parser) -> list:
    st = os.stat(path)
    hit = _cache.get(path)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    recs = parser(path)
    _cache[path] = (st.st_mtime, st.st_size, recs)
    return recs


def _parse_claude_file(path: str) -> list[tuple]:
    """(key, ts, model, input, cache_create, cache_read, output, session) 목록."""
    out = []
    with open(path, errors="ignore") as fp:
        for line in fp:
            if '"usage"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = d.get("message")
            if not isinstance(m, dict) or "usage" not in m or not d.get("timestamp"):
                continue
            u = m["usage"]
            key = f"{m.get('id')}:{d.get('requestId')}"
            out.append((
                key,
                _ts(d["timestamp"]),
                m.get("model") or "?",
                u.get("input_tokens", 0) or 0,
                u.get("cache_creation_input_tokens", 0) or 0,
                u.get("cache_read_input_tokens", 0) or 0,
                u.get("output_tokens", 0) or 0,
                d.get("sessionId"),
            ))
    return out


def _window(raw: dict | None, pct_key: str, reset_key: str) -> Window:
    if not isinstance(raw, dict):
        return Window()
    pct = raw.get(pct_key)
    reset = raw.get(reset_key)
    reset_dt = None
    try:
        if isinstance(reset, (int, float)):
            reset_dt = datetime.fromtimestamp(reset, timezone.utc)
        elif isinstance(reset, str):
            reset_dt = _ts(reset)
            if reset_dt.tzinfo is None:
                reset_dt = reset_dt.replace(tzinfo=timezone.utc)
    except (OSError, OverflowError, ValueError):
        pass
    try:
        return Window(float(pct) if pct is not None else None, reset_dt)
    except (OverflowError, TypeError, ValueError):
        return Window()


def pick_fresher_window(a: Window, b: Window, now: datetime) -> Window:
    """Prefer active windows, then the latest known reset, then higher usage."""
    active = [w for w in (a, b)
              if w.used_percent is not None and (w.resets_at is None or w.resets_at > now)]
    return max(active, key=lambda w: (w.resets_at is not None, w.resets_at or datetime.min.replace(tzinfo=timezone.utc), w.used_percent),
               default=Window())


def _read_claude_status(host: str | None) -> dict | None:
    if host is not None:
        cached = _remote_claude_cache.get(host)
        if cached is not None and time.monotonic() - cached[0] < 25:
            return cached[1]

    try:
        if host is None:
            with open(CLAUDE_STATUS, encoding="utf-8") as fp:
                snap = json.load(fp)
        else:
            result = subprocess.run(
                ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host,
                 "cat", "~/.cache/d200/claude_status.json"],
                capture_output=True, text=True, timeout=10, check=True,
            )
            snap = json.loads(result.stdout)
        snap = snap if isinstance(snap, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        snap = None

    if host is not None:
        _remote_claude_cache[host] = (time.monotonic(), snap)
    return snap


def claude_usage(now: datetime | None = None, hosts: list[str | None] | None = None) -> ClaudeUsage:
    now = now or datetime.now(timezone.utc)
    local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)

    seen: set[str] = set()
    recs = []
    for f in _recent_files(CLAUDE_GLOB):
        for r in _parse_cached(f, _parse_claude_file):
            if r[0] in seen:  # 스트리밍 중복 제거
                continue
            seen.add(r[0])
            recs.append(r)
    recs.sort(key=lambda r: r[1])

    u = ClaudeUsage()
    sessions: set[str] = set()
    # 5시간 블록 (ccusage 방식): 이전 메시지와 5시간 이상 벌어지거나 블록이 끝나면 새 블록
    block_start: datetime | None = None
    block_tokens = 0
    last_ts: datetime | None = None
    for _, ts, model, inp, cc, cr, outp, sid in recs:
        billable = inp + cc + outp
        if ts >= week_start:
            u.week_tokens += billable
        if ts >= local_midnight:
            u.today_tokens += billable
            u.today_output += outp
            u.today_cache_read += cr
            u.today_messages += 1
            u.by_model[model] = u.by_model.get(model, 0) + billable
            if sid:
                sessions.add(sid)
        if block_start is None or ts - block_start >= BLOCK or (last_ts and ts - last_ts >= BLOCK):
            block_start = ts.replace(minute=0, second=0, microsecond=0)
            block_tokens = 0
        block_tokens += billable
        last_ts = ts
    u.today_sessions = len(sessions)
    if block_start and now - block_start < BLOCK:
        u.block_tokens = block_tokens
        u.block_end = block_start + BLOCK

    # statusline 스냅샷의 공식 한도 사용률을 창별로 병합한다.
    for host in config.CLAUDE_HOSTS if hosts is None else hosts:
        snap = _read_claude_status(host)
        rl = (snap or {}).get("rate_limits")
        if not isinstance(rl, dict):
            continue
        five_hour = _window(rl.get("five_hour"), "used_percentage", "resets_at")
        seven_day = _window(rl.get("seven_day"), "used_percentage", "resets_at")
        u.five_hour = pick_fresher_window(u.five_hour, five_hour, now)
        u.seven_day = pick_fresher_window(u.seven_day, seven_day, now)
    return u


def parse_claude_limits(payload: dict) -> ClaudeUsage:
    """Claude OAuth usage 응답의 전체·모델별 한도. 알 수 없는 내부 버킷은 표시하지 않는다."""
    out = ClaudeUsage(
        five_hour=_window(payload.get("five_hour"), "utilization", "resets_at"),
        seven_day=_window(payload.get("seven_day"), "utilization", "resets_at"),
    )
    seen: set[str] = set()
    for row in payload.get("limits") or []:
        if not isinstance(row, dict) or row.get("kind") not in ("weekly_scoped", "model_scoped"):
            continue
        scope = row.get("scope") if isinstance(row.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        name = str(model.get("display_name") or model.get("id") or "").strip()
        pct_key = "percent_precise" if row.get("percent_precise") is not None else "percent"
        window = _window(row, pct_key, "resets_at")
        if not name or window.used_percent is None:
            continue
        seen.add(name.lower())
        out.model_limits.append(ModelWindow(name, window, 7 * 24 * 60))

    # Older responses expose these as top-level fields instead of limits[].
    for key, name in (("seven_day_opus", "Opus"), ("seven_day_sonnet", "Sonnet"),
                      ("seven_day_fable", "Fable")):
        window = _window(payload.get(key), "utilization", "resets_at")
        if name.lower() not in seen and window.used_percent is not None:
            out.model_limits.append(ModelWindow(name, window, 7 * 24 * 60))
    return out


def claude_live() -> ClaudeUsage | None:
    """Claude Code OAuth 사용량 API. 일시 실패하면 마지막 성공값을 15분간 유지한다."""
    import ssl
    import urllib.request

    global _claude_live_cache, _claude_live_retry_at
    now = time.monotonic()
    if _claude_live_cache and now - _claude_live_cache[0] < LIVE_REFRESH_SEC:
        return _claude_live_cache[1]
    if _claude_live_cache is None:
        try:
            if time.time() - os.path.getmtime(CLAUDE_LIVE_STATUS) < LIVE_CACHE_SEC:
                with open(CLAUDE_LIVE_STATUS, encoding="utf-8") as fp:
                    cached_payload = json.load(fp)
                cached = parse_claude_limits(cached_payload)
                _claude_live_cache = (now, cached)
                return cached
        except Exception:
            pass
    if now < _claude_live_retry_at:
        return (_claude_live_cache[1] if _claude_live_cache and
                now - _claude_live_cache[0] < LIVE_CACHE_SEC else None)

    try:
        import certifi

        root = os.environ.get("CLAUDE_CONFIG_DIR") or f"{HOME}/.claude"
        with open(f"{root}/.credentials.json", encoding="utf-8") as fp:
            oauth = json.load(fp)["claudeAiOauth"]
        req = urllib.request.Request(
            "https://api.anthropic.com/api/oauth/usage",
            headers={
                "Authorization": f"Bearer {oauth['accessToken']}",
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": "claude-code",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=8,
                                    context=ssl.create_default_context(cafile=certifi.where())) as response:
            payload = json.loads(response.read())
        result = parse_claude_limits(payload) if isinstance(payload, dict) else None
        if result is not None:
            _claude_live_cache = (time.monotonic(), result)
            os.makedirs(os.path.dirname(CLAUDE_LIVE_STATUS), exist_ok=True)
            temporary = f"{CLAUDE_LIVE_STATUS}.{os.getpid()}.tmp"
            with open(temporary, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, ensure_ascii=False)
            os.replace(temporary, CLAUDE_LIVE_STATUS)
        return result
    except Exception:
        _claude_live_retry_at = time.monotonic() + 60
        return (_claude_live_cache[1] if _claude_live_cache and
                time.monotonic() - _claude_live_cache[0] < LIVE_CACHE_SEC else None)


def _parse_codex_file(path: str) -> list[tuple]:
    """(ts, last_total_tokens, rate_limits) 목록."""
    out = []
    with open(path, errors="ignore") as fp:
        for line in fp:
            if '"token_count"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            p = d.get("payload") or {}
            if p.get("type") != "token_count":
                continue
            info = p.get("info") or {}
            last = (info.get("last_token_usage") or {}).get("total_tokens", 0) or 0
            out.append((_ts(d["timestamp"]), last, p.get("rate_limits")))
    return out


def codex_usage(now: datetime | None = None) -> CodexUsage:
    now = now or datetime.now(timezone.utc)
    local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)
    c = CodexUsage()
    latest_rl: tuple[datetime, dict] | None = None
    for f in _recent_files(CODEX_GLOB):
        for ts, tokens, rl in _parse_cached(f, _parse_codex_file):
            if ts >= week_start:
                c.week_tokens += tokens
            if ts >= local_midnight:
                c.today_tokens += tokens
            if rl and (latest_rl is None or ts > latest_rl[0]):
                latest_rl = (ts, rl)
    if latest_rl:
        ts, rl = latest_rl
        c.updated = ts
        parsed = parse_codex_limits(rl)
        c.primary = parsed.primary
        c.secondary = parsed.secondary
        c.primary_window_min = parsed.primary_window_min
        c.model_limits = parsed.model_limits
        c.credits = parsed.credits
    return c


def _codex_window(raw: dict | None) -> tuple[Window, int | None]:
    if not isinstance(raw, dict):
        return Window(), None
    reset = raw.get("reset_at") or raw.get("resets_at")
    reset_dt = None
    try:
        if isinstance(reset, (int, float)):
            reset_dt = datetime.fromtimestamp(reset, timezone.utc)
        elif isinstance(reset, str):
            reset_dt = _ts(reset)
    except (OSError, OverflowError, ValueError):
        pass
    try:
        used = float(raw["used_percent"]) if raw.get("used_percent") is not None else None
    except (OverflowError, TypeError, ValueError):
        used = None
    try:
        seconds = raw.get("limit_window_seconds")
        if not seconds and raw.get("window_minutes"):
            seconds = int(raw["window_minutes"]) * 60
        minutes = int(seconds) // 60 if seconds else None
    except (OverflowError, TypeError, ValueError):
        minutes = None
    return Window(used, reset_dt), minutes


def parse_codex_limits(payload: dict) -> CodexUsage:
    """Codex wham/usage 응답의 기본 창과 additional_rate_limits 모델 창."""
    rate = payload.get("rate_limit") or payload
    if not isinstance(rate, dict):
        rate = {}
    out = CodexUsage()
    out.primary, out.primary_window_min = _codex_window(rate.get("primary_window") or rate.get("primary"))
    out.secondary, _ = _codex_window(rate.get("secondary_window") or rate.get("secondary"))
    for item in payload.get("additional_rate_limits") or rate.get("additional_rate_limits") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("normal_model_slug") or item.get("limit_name") or
                   item.get("metered_feature") or "").strip()
        limits = item.get("rate_limit") or item
        windows = [_codex_window(limits.get(key)) for key in
                   ("primary_window", "secondary_window", "primary", "secondary")]
        usable = [(window, minutes) for window, minutes in windows if window.used_percent is not None]
        if name and usable:
            window, minutes = max(usable, key=lambda pair: pair[0].used_percent or 0)
            out.model_limits.append(ModelWindow(name, window, minutes))
    credits = payload.get("credits") or rate.get("credits") or {}
    if isinstance(credits, dict):
        balance = credits.get("balance")
        out.credits = "무제한" if credits.get("unlimited") else (str(balance) if balance is not None else None)
    return out


def codex_live() -> CodexUsage | None:
    """ChatGPT 백엔드에서 Codex 한도를 실시간 조회 (Codex CLI 의 /status 와 같은 출처).

    ~/.codex/auth.json 의 토큰을 사용한다. 실패하면 None (호출 측에서 로그 값으로 대체).
    """
    import ssl
    import urllib.request

    global _codex_live_cache

    try:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
        tokens = json.load(open(f"{HOME}/.codex/auth.json"))["tokens"]
        req = urllib.request.Request(
            "https://chatgpt.com/backend-api/wham/usage",
            headers={
                "Authorization": f"Bearer {tokens['access_token']}",
                "ChatGPT-Account-Id": tokens.get("account_id", ""),
                "User-Agent": "codex-cli",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
            d = json.loads(r.read())
    except Exception:
        return (_codex_live_cache[1] if _codex_live_cache and
                time.monotonic() - _codex_live_cache[0] < LIVE_CACHE_SEC else None)

    c = parse_codex_limits(d)
    c.updated = datetime.now(timezone.utc)
    _codex_live_cache = (time.monotonic(), c)
    return c


def human(n: float) -> str:
    """1234567 -> 1.2M"""
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(int(n))


def until(dt: datetime | None, now: datetime | None = None) -> str:
    """남은 시간을 '3h12m' / '2d5h' 형식으로."""
    if not dt:
        return "-"
    sec = (dt - (now or datetime.now(timezone.utc))).total_seconds()
    if sec <= 0:
        return "리셋됨"
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return f"{d}d{h}h" if d else (f"{h}h{m:02d}m" if h else f"{m}m")


if __name__ == "__main__":
    t = time.time()
    cu, xu = claude_usage(), codex_usage()
    print(f"[{time.time() - t:.2f}s]")
    print("Claude:", cu)
    print("Codex:", xu)
