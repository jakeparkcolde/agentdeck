"""대시보드 페이지 구성.

공통 하단 줄: [◀ 이전][페이지 n/N][다음 ▶] + 오른쪽 넓은 칸 시계
  - 버튼 10/12 로 페이지 넘김, 11 은 즉시 갱신(길게 누르면 밝기 등 추후 확장)

페이지 1 · 요약      : LLM 당 한 칸(남은 % + 5H/주간 미니 게이지), 페이스, 추천, 스튜디오 요약
페이지 2 · 한도 그리드 : 공급자마다 2×2 네 칸, 한 화면에 두 공급자
페이지 3 · 스튜디오    : Herdr 스튜디오 프로젝트/에이전트 현황
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from config import CFG
from d200 import Button
from machines import MachineStat, Volume, external_drives
from remote_herdr import TOWER_SPACE, Member, StudioState, TowerMeta, Workspace, child_kinds, tower_split
from usage import until

BG = "#16161e"
NAV_BG = "#24283b"
DIM = "#565f89"
GREEN, YELLOW, RED = "#9ece6a", "#e0af68", "#f7768e"


@dataclass
class Limit:
    """한 LLM 의 한도 창 하나 (남은 비율 기준)."""

    remaining: float | None  # 0~1, None = 정보 없음
    reset: datetime | None
    window: timedelta


@dataclass
class QuotaSlot:
    """공급자 상세 화면의 한 칸. limit 이 없으면 title/sub 상태 문구를 표시한다."""

    label: str
    limit: Limit | None = None
    title: str | None = None
    sub: str = ""
    show_reset: bool = False


@dataclass
class LLM:
    name: str
    color: str
    five: Limit | None = None
    week: Limit | None = None
    model_limits: list[tuple[str, Limit]] = field(default_factory=list)
    extra: str = ""  # 예: 크레딧
    login: bool = False  # 로그인이 풀려 한도를 못 읽는 상태 (칸을 길게 누르면 로그인 창)
    bars: list[tuple] | None = None
    week_note: str = ""
    detail_slots: list[QuotaSlot] = field(default_factory=list)

    def binding(self) -> Limit | None:
        """더 빡빡한(남은 게 적은) 창."""
        cands = [x for x in (self.five, self.week, *(lim for _, lim in self.model_limits))
                 if x and x.remaining is not None]
        return min(cands, key=lambda x: x.remaining) if cands else None


def color_for(remaining: float | None) -> str:
    if remaining is None:
        return DIM
    if remaining > 0.4:
        return GREEN
    if remaining > 0.15:
        return YELLOW
    return RED


def pace(lim: Limit | None, now: datetime) -> float | None:
    """사용률 - 경과율 (양수 = 시간 대비 빨리 쓰는 중). 퍼센트 포인트."""
    if not lim or lim.remaining is None or not lim.reset:
        return None
    left = (lim.reset - now).total_seconds() / lim.window.total_seconds()
    elapsed = min(1.0, max(0.0, 1 - left))
    return (1 - lim.remaining - elapsed) * 100


@dataclass
class Forecast:
    """지금 속도를 그대로 이어 간다고 볼 때의 경고."""

    kind: str  # "fast" = 리셋 전에 바닥남, "waste" = 리셋 때 많이 남아 사라짐
    hours: float | None = None  # fast: 바닥까지 남은 시간
    leftover: float | None = None  # waste: 리셋 때 남을 비율 (0~1)


FAST_MARGIN = 0.9  # 바닥 예상 시각이 리셋보다 10% 이상 이를 때만 (리셋 직전 소진은 정상)
WASTE_NEAR = 0.35  # 창의 마지막 35% 구간에 들어왔을 때만 "다 못 씀" 판단
WASTE_MIN = 0.3  # 리셋 때 30% 이상 남을 것 같을 때만


def forecast(lim: Limit | None, now: datetime, waste: bool = False) -> Forecast | None:
    """너무 빨리 쓰는 중이면 fast, (waste=True 이고) 리셋까지 다 못 쓸 것 같으면 waste, 아니면 None.

    지금까지의 평균 속도를 남은 시간에도 그대로 쓴다고 가정한다. 창 시작 직후(10% 이전)나
    거의 안 쓴 상태(5% 미만)는 속도를 믿기 어려워 "fast" 판단을 하지 않는다.
    """
    if not lim or lim.remaining is None or not lim.reset:
        return None
    total = lim.window.total_seconds()
    left = (lim.reset - now).total_seconds()
    if left <= 0 or left > total:
        return None
    elapsed, used = total - left, 1 - lim.remaining
    rate = used / elapsed if elapsed > 0 else 0.0  # 초당 쓰는 비율
    if elapsed >= 0.1 * total and used >= 0.05 and rate > 0:
        empty_in = lim.remaining / rate
        if empty_in < left * FAST_MARGIN:
            return Forecast("fast", hours=empty_in / 3600)
    if waste and left <= WASTE_NEAR * total:
        leftover = lim.remaining - rate * left
        if leftover >= WASTE_MIN:
            return Forecast("waste", leftover=leftover)
    return None


def forecast_text(f: Forecast) -> str:
    if f.kind == "fast":
        h = f.hours or 0
        return f"{max(1, round(h))}시간 뒤 바닥" if h < 48 else f"{round(h / 24)}일 뒤 바닥"
    return f"리셋 때 ~{round((f.leftover or 0) * 100)}% 남음"


def warn_color(f: Forecast | None) -> str | None:
    return None if f is None else (RED if f.kind == "fast" else YELLOW)


WARN_TINT = {RED: "#4a1d26", YELLOW: "#4a3b14"}  # 막대가 있는 칸용 어두운 바탕 (막대·글자가 보이게)


def warn_fill(b: Button, f: Forecast | None) -> Button:
    """경고 칸을 눈에 띄게: 칸 전체를 경고 색으로 칠하고 글자는 어둡게 (테두리만으로는 잘 안 보임)."""
    col = warn_color(f)
    if col:
        b.bg, b.fg, b.accent, b.header_fg, b.border = col, "#16161e", "#16161e", "#16161e", None
    return b


def llm_forecast(m: "LLM", now: datetime) -> Forecast | None:
    """칸 하나에 띄울 가장 급한 경고: 바닥 예상(5H·주간) > 주간 다 못 씀."""
    fs = [forecast(m.five, now), forecast(m.week, now, waste=True)]
    fs += [forecast(lim, now, waste=lim.window >= timedelta(days=1)) for _, lim in m.model_limits]
    fast = [f for f in fs if f and f.kind == "fast"]
    if fast:
        return min(fast, key=lambda f: f.hours or 0)
    return next((f for f in fs if f), None)


def pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


# ---------- 공통 ----------
def nav(page: int, total: int, brightness: int, middle: tuple[str, str] | None = None) -> dict[int, Button]:
    """middle: (제목, 아래 줄) 로 가운데 버튼 문구를 바꿀 수 있다 (예: 히트맵 보기 전환)."""
    if middle:
        return {
            10: Button(header="이전", title="◀", sub="", bg=NAV_BG, accent=DIM),
            11: Button(header=f"{page}/{total} 페이지", title=middle[0], sub=middle[1], bg=NAV_BG, accent=DIM),
            12: Button(header="다음", title="▶", sub="", bg=NAV_BG, accent=DIM),
        }
    return {
        10: Button(header="이전", title="◀", sub="", bg=NAV_BG, accent=DIM),
        11: Button(header=f"{page}/{total} 페이지", title="홈", sub=f"길게: 밝기 {brightness}", bg=NAV_BG, accent=DIM),
        12: Button(header="다음", title="▶", sub="", bg=NAV_BG, accent=DIM),
    }


# ---------- 페이지 1: 요약 ----------
def login_tile(header: str) -> Button:
    return Button(header=header, title="로그인", sub="길게: 로그인", bg=BG, accent=YELLOW, border=YELLOW)


def llm_tile(m: LLM, now: datetime | None = None) -> Button:
    if m.login:
        return login_tile(m.name)
    b = m.binding()
    warn = warn_color(llm_forecast(m, now)) if now else None
    bars = m.bars
    if bars is None:
        five = m.five.remaining if m.five else None
        week = m.week.remaining if m.week else None
        bars = [("5H", five, color_for(five)), ("주간", week, color_for(week))]
        model = min(((name, lim) for name, lim in m.model_limits if lim.remaining is not None),
                    key=lambda item: item[1].remaining, default=None)
        if model:
            bars.append((model[0], model[1].remaining, color_for(model[1].remaining)))
    return Button(
        header=m.name,
        title="" if m.bars is not None else pct(b.remaining if b else None),
        bg=WARN_TINT[warn] if warn else BG,
        accent=warn or m.color,
        bars=bars,
        border=warn or (RED if b and b.remaining is not None and b.remaining < 0.15 else None),
        sub=f"리셋 {until(b.reset)}" if b else "",
    )


def reset_list(llms: list[LLM], now: datetime) -> list[tuple[str, str, datetime, float | None]]:
    """요약의 리셋 칸이 보여 줄 순서: [(LLM 이름, 창, 리셋 시각, 남은 비율)].

    맨 앞 = 원래의 '다음 리셋' (쓰기 시작한 창 중 가장 먼저 리셋). 그 뒤는 나머지 모든 창을 리셋 순서대로
    (아직 안 쓴 창도 포함: 다른 서비스 리셋 날짜를 보려고 누를 때).
    """
    every = sorted(((m.name, label, lim.reset, lim.remaining) for m in llms
                    for label, lim in (("5H", m.five), ("주간", m.week), *m.model_limits)
                    if lim and lim.reset and lim.reset > now),
                   key=lambda x: x[2])
    used = [e for e in every if (e[3] or 0) < 0.999]
    return [used[0]] + [e for e in every if e is not used[0]] if used else every


def reset_tile(llms: list[LLM], now: datetime, pick: int = 0) -> Button:
    """리셋 칸. pick 0 = 다음 리셋, 누를 때마다 다음 항목 (reset_list 순서로 돌아간다).

    쓰기 시작한 창이 하나도 없으면 원래처럼 pick 0 은 빈 칸이고, 누르면 안 쓴 창들의 리셋을 보여 준다.
    """
    items = reset_list(llms, now)
    has_next = bool(items) and (items[0][3] or 0) < 0.999
    seq: list = items if has_next else [None, *items]
    entry = seq[pick % len(seq)] if seq else None
    if entry is None:
        return Button(bg=BG)
    name, label, reset, remaining = entry
    n = items.index(entry)
    header = "다음 리셋" if has_next and n == 0 else f"리셋 {n + 1}/{len(items)}"
    sub = f"{name.split()[0]} {label}" + (" · 안 씀" if (remaining or 0) >= 0.999 else "")
    return Button(header=header, title=until(reset, now), sub=sub, bg=BG, accent=DIM)


def page_summary(llms: list[LLM], studio: StudioState, now: datetime, blink_on: bool = False,
                 reset_pick: int = 0) -> dict[int, Button]:
    p: dict[int, Button] = {i: Button(bg=BG) for i in (0, 1, 2, 5, 6, 7)}  # 안 쓰는 LLM 자리는 빈 칸
    for i, m in enumerate(llms[:3]):
        p[i] = llm_tile(m, now)
    # 추천: 가장 여유 있는 LLM
    ranked = sorted((m for m in llms if m.binding()), key=lambda m: m.binding().remaining, reverse=True)
    if ranked:
        best = ranked[0]
        p[3] = Button(header="지금 쓰기 좋은", title=best.name.split()[0], sub=f"여유 {pct(best.binding().remaining)}",
                      bg=BG, accent=best.color)
    else:
        p[3] = Button(bg=BG)
    # 다음 리셋 (다 남아 있는 창 = 아직 안 씀 은 제외). 누르면 다른 서비스·창의 리셋을 차례로 (reset_list)
    p[4] = reset_tile(llms, now, reset_pick)
    # 2줄: 주간 페이스 3칸 + 스튜디오 2칸
    for i, m in enumerate(llms[:3]):
        pc, fc = pace(m.week, now), forecast(m.week, now, waste=True)
        if fc:  # 경고: 지금 속도면 리셋 전에 바닥 / 리셋 때 많이 남음
            p[5 + i] = warn_fill(Button(header=f"{m.name.split()[0]} 페이스",
                                        title="바닥 예상" if fc.kind == "fast" else "남음 예상", sub=forecast_text(fc)), fc)
        elif pc is None:
            p[5 + i] = Button(header=f"{m.name.split()[0]} 페이스", title="-", sub="정보 없음", bg=BG, accent=m.color)
        else:
            tag = "과속" if pc > 10 else ("여유" if pc < -10 else "적정")
            col = RED if pc > 10 else (GREEN if pc < -10 else YELLOW)
            p[5 + i] = Button(header=f"{m.name.split()[0]} 페이스", title=tag, sub=f"시간 대비 {pc:+.0f}%p", bg=BG, accent=col)
    if studio.attention or studio.done:  # 결정 필요(노랑) / 완료 알림(초록): 깜빡임, 누르면 해당 창으로
        title, color = (f"결정 {studio.attention}", YELLOW) if studio.attention else (f"완료 {studio.done}", GREEN)
        p[8] = Button(header="스튜디오", title=title, sub="눌러서 이동",
                      bg=color if blink_on else BG, fg="#16161e" if blink_on else "#ffffff",
                      accent="#16161e" if blink_on else color, border=None if blink_on else color)
    else:
        p[8] = Button(header="스튜디오", title="ON" if studio.online else "OFF",
                      sub=f"작업 {studio.working}", bg=BG, accent=GREEN if studio.online else RED)
    p[9] = Button(header="갱신", title=now.astimezone().strftime("%H:%M"), sub="30초마다", bg=BG, accent=DIM)
    return p


# ---------- 페이지 2: 한도 그리드 (열 = LLM, 1줄 5H, 2줄 주간) ----------
def credit_tiles(name: str, color: str, d: dict, now: datetime) -> tuple[Button, Button]:
    """웹 크레딧 서비스(Flow, Higgsfield): 위 칸 = 남은 크레딧, 아래 칸 = 요금제와 마지막 확인 시각."""
    reset = datetime.fromisoformat(d["reset"]) if d.get("reset") else None
    credits, total = d.get("credits"), d.get("total")
    if reset:
        sub = f"리셋 {until(reset, now)}"
    elif total:
        sub = f"/ {total:,}"
    else:
        sub = "리셋 정보 없음"
    top = Button(header=f"{name} 크레딧", title="-" if credits is None else f"{credits:,}", sub=sub, bg=BG,
                 accent=color, ratio=(credits / total) if credits is not None and total else None)
    checked = datetime.fromisoformat(d["checked"]) if d.get("checked") else None
    stale = checked is None or (now - checked).total_seconds() > 3 * 3600
    bottom = Button(header=f"{name} 요금제", title=d.get("tier") or "-",
                    sub=("갱신 " + checked.strftime("%H:%M")) if checked else "확인 전",
                    bg=BG, accent=DIM if stale else color)
    return top, bottom


def _detail_slots(m: LLM) -> list[QuotaSlot]:
    """항상 네 칸. 구형 호출자는 기본 두 창과 모델 창으로 자동 구성한다."""
    if m.detail_slots:
        slots = list(m.detail_slots[:4])
    else:
        models = sorted(m.model_limits, key=lambda item: item[1].remaining if item[1].remaining is not None else 2)
        slots = [QuotaSlot("5H", m.five), QuotaSlot("주간", m.week)]
        slots += [QuotaSlot(name, lim) for name, lim in models[:2]]
    while len(slots) < 4:
        slots.append(QuotaSlot("추가 한도", title="-", sub="없음"))
    return slots


def _quota_tile(provider: str, color: str, slot: QuotaSlot, now: datetime, login: bool = False) -> Button:
    header = f"{provider.split()[0]} {slot.label}"
    if login:
        return login_tile(header)
    lim = slot.limit
    if lim is None or lim.remaining is None:
        return Button(header=header, title=slot.title or "-", sub=slot.sub or "없음", bg=BG, accent=color)
    fc = forecast(lim, now, waste=lim.window >= timedelta(days=1))
    sub = slot.sub or (f"리셋 {until(lim.reset, now)}" if slot.show_reset or not fc else forecast_text(fc))
    tile = warn_fill(Button(header=header, title=pct(lim.remaining), sub=sub, bg=BG,
                            accent=color, ratio=lim.remaining), fc)
    tile.accent = color
    return tile


def quota_page_count(llms: list[LLM], credits: list[tuple[str, str, dict]] | None = None) -> int:
    """한 화면에 두 공급자씩 표시한다."""
    return max(1, (len(llms) + len(credits or []) + 1) // 2)


def _credit_slots(name: str, color: str, d: dict, now: datetime) -> tuple[str, str, list[QuotaSlot]]:
    top, bottom = credit_tiles(name, color, d, now)
    return name, color, [
        QuotaSlot("크레딧", title=top.title, sub=top.sub),
        QuotaSlot("요금제", title=bottom.title, sub=bottom.sub),
        QuotaSlot("추가 한도", title="-", sub="없음"),
        QuotaSlot("상태", title="정상" if d else "-", sub="웹에서 수집" if d else "확인 전"),
    ]


def page_grid(llms: list[LLM], now: datetime, credits: list[tuple[str, str, dict]] | None = None,
              page: int = 0) -> dict[int, Button]:
    """공급자당 2×2 네 칸. 세 번째 공급자부터는 오른쪽 이전/다음 칸으로 넘긴다."""
    providers: list[tuple[str, str, list[QuotaSlot], bool]] = [
        (m.name, m.color, _detail_slots(m), m.login) for m in llms
    ]
    providers += [(*_credit_slots(name, color, data, now), False) for name, color, data in credits or []]
    pages = quota_page_count(llms, credits)
    page %= pages
    shown = providers[page * 2:page * 2 + 2]
    positions = ((0, 1, 5, 6), (2, 3, 7, 8))
    p = {i: Button(bg=BG) for i in range(10)}
    for (name, color, slots, login), indexes in zip(shown, positions):
        for slot, idx in zip(slots, indexes):
            p[idx] = _quota_tile(name, color, slot, now, login)
    if pages > 1:
        p[4] = Button(header="이전 공급자", title="◀", sub=f"{page + 1}/{pages}", bg=NAV_BG, accent=DIM)
        p[9] = Button(header="다음 공급자", title="▶", sub=f"{page + 1}/{pages}", bg=NAV_BG, accent=DIM)
    return p


# ---------- 페이지 3: 스튜디오 ----------
# 색 테마: 총괄 = 보라, 스튜디오 = 파랑 (알림 노랑/초록은 공통)
STUDIO_THEME = {"bg": BG, "accent": "#7aa2f7", "idle": DIM}
TOWER_THEME = {"bg": "#2a2142", "accent": "#bb9af7", "idle": "#a493d6"}


def _alert_tile(header: str, title: str, sub: str, color: str, blink_on: bool, theme: dict = STUDIO_THEME,
                raw: bool = False) -> Button:
    if blink_on:
        return Button(header=header, raw_header=raw, title=title, sub=sub, bg=color, fg="#16161e", accent="#16161e")
    return Button(header=header, raw_header=raw, title=title, sub=sub, bg=theme["bg"], accent=color, border=color)


# 작업 현황 칸의 프로젝트 이름: "large"(기본) = 이름을 크게 두 줄까지, "small" = 원래처럼 위 작은 줄
AGENT_NAMES: str = CFG.get("agent_names", "large")
# 에이전트 구분: 이름 뒤 띠 색 + 아래 줄 이름 (덱 LCD 에서 글씨 색만으로는 구별이 안 돼서 넓은 띠로).
# C=Claude Code, X=Codex, A=agy. config.json "agent_colors" 로 바꿀 수 있다
AGENT_COLORS: dict[str, str] = {"C": "#d9773f", "X": "#3a8fd9", "A": "#9a6fd9", **(CFG.get("agent_colors") or {})}
AGENT_LABELS: dict[str, str] = {"C": "Claude", "X": "Codex", "A": "AGY"}


def studio_tile(w: Workspace, blink_on: bool, header: str | None = None, theme: dict = STUDIO_THEME) -> Button:
    """스튜디오 한 칸: 알림(결정/완료) 깜빡임 + 실행 중 에이전트 수."""
    raw = header is None  # 스튜디오 이름(사용자 데이터)은 번역하지 않음
    header = header or w.name.replace(" · 스튜디오", "")
    # 아래 줄: 에이전트 종류별 개수 + 지금 실행 중인 수. 프로젝트 칸은 Claude · Codex 처럼 이름으로 (한 개면 숫자 생략)
    kinds = sorted(k for k, n in w.agents.items() if n)
    if raw and kinds:
        mix = " ".join(AGENT_LABELS.get(k, k) + (str(w.agents[k]) if len(kinds) > 1 or w.agents[k] > 1 else "")
                       for k in kinds)
    else:
        mix = " ".join(f"{k}{v}" for k, v in sorted(w.agents.items()))
    running = f"{mix} · 실행 {w.working}" if mix else f"실행 {w.working}"
    if w.attention:
        b = _alert_tile(header, f"결정 {w.attention}", running, YELLOW, blink_on, theme, raw)
    elif w.done:
        b = _alert_tile(header, f"완료 {w.done}", running, GREEN, blink_on, theme, raw)
    elif w.working:
        b = Button(header=header, raw_header=raw, title=f"작업 {w.working}", sub=running, bg=theme["bg"], accent=theme["accent"],
                   border=theme["accent"])
    else:
        b = Button(header=header, raw_header=raw, title="대기", sub=running, bg=theme["bg"], accent=theme["idle"])
    b.name_first = raw and AGENT_NAMES != "small"  # 프로젝트 칸만 (기타 총괄 같은 고정 이름은 그대로)
    if b.name_first and not (w.attention or w.done or w.working):
        b.accent = "#ffffff"  # 큰 모양에선 상태 글씨를 accent 로 칠하므로, 대기는 흐린 회색 대신 흰색 (덱에서 잘 읽히게)
    # 이름 뒤 띠 = 에이전트 색 (테두리·깜빡임·상태 글씨는 상태 색). 섞여 있으면 띠를 나눠 칠한다
    colors = [AGENT_COLORS[k] for k in kinds if k in AGENT_COLORS]
    if b.name_first and colors:
        b.header_bg = colors[0] if len(colors) == 1 else colors
        b.header_fg = "#16161e"
    return b


APP_LABEL = {"claude-code": "Claude", "codex": "Codex", "antigravity": "AGY"}


def children_text(kinds: list[tuple[str, str | None]], app: str) -> str:
    """하위 에이전트 요약: '하위 X2 · 실행 2' / 없으면 pane 자신의 종류."""
    if not kinds:
        return app
    counts: dict[str, int] = {}
    for k, _ in kinds:
        counts[k] = counts.get(k, 0) + 1
    mix = " ".join(f"{k}{v}" for k, v in sorted(counts.items(), key=lambda x: x[0] == "기타"))
    running = sum(1 for _, st in kinds if st == "working")
    return f"하위 {mix}" + (f" · 실행 {running}" if running else "")


def pane_tile(tower: Workspace, m: Member, name: str, kinds: list, blink_on: bool) -> Button:
    th = TOWER_THEME
    header = (name or "총괄").replace(" 총괄", "") or "총괄"
    sub = children_text(kinds, APP_LABEL.get(m.app or "", ""))
    st = tower.state_of(m.term)
    if st == "attention":
        return _alert_tile(header, "결정", sub, YELLOW, blink_on, th, True)
    if st == "done":
        return _alert_tile(header, "완료", sub, GREEN, blink_on, th, True)
    if st == "working":
        return Button(header=header, raw_header=True, title="작업 중", sub=sub, bg=th["bg"], accent=th["accent"], border=th["accent"])
    if any(k_st == "working" for _, k_st in kinds):  # 총괄은 쉬는데 하위가 일하는 중
        return Button(header=header, raw_header=True, title="위임 중", sub=sub, bg=th["bg"], accent=th["accent"], border="#7a5fc0")
    return Button(header=header, raw_header=True, title="대기", sub=sub, bg=th["bg"], accent=th["idle"])


def page_studio(studio: StudioState, blink_on: bool, row: list[Workspace], meta: TowerMeta | None = None) -> dict[int, Button]:
    """작업 현황.

    윗줄  : 총괄 스튜디오(보라) — 리드 탭 pane 4칸(이름 + 하위 에이전트) + 나머지 탭을 묶은 '기타 총괄' 1칸
    가운데: 스튜디오 5칸 (row 순서, 대시보드가 알림 우선으로 정해 넘긴다)
    결정 필요(노랑)·완료 알림(초록)은 blink_on 일 때 반전되어 깜빡인다.
    """
    p: dict[int, Button] = {i: Button(bg=BG) for i in range(10)}
    if not studio.online:
        p[0] = Button(header="스튜디오", title="OFF", sub="연결 안 됨·미설정", bg=BG, accent=RED)
        return p
    tower = next((w for w in studio.workspaces if w.name == TOWER_SPACE), None)
    if tower:
        panes, rest = tower_split(tower)
        meta = meta or TowerMeta({}, {})
        for i, m in enumerate(panes[:4]):
            p[i] = pane_tile(tower, m, meta.names.get(m.term, f"총괄 {i + 1}"), child_kinds(meta, m), blink_on)
        p[4] = studio_tile(rest, blink_on, header="기타 총괄", theme=TOWER_THEME)
    if tower:
        for i, w in enumerate(row[:5]):
            p[5 + i] = studio_tile(w, blink_on)
    else:  # 리드 스페이스가 없으면(훅 방식 등) 10칸 모두 프로젝트
        for i, w in enumerate(row[:10]):
            p[i] = studio_tile(w, blink_on)
    return p

# ---------- 페이지 4: 머신 (열 = 컴퓨터, 윗줄 자원 게이지, 아랫줄 디스크 남은 용량) ----------
def used_color(pct: float, warn: float = 70, crit: float = 85) -> str:
    return RED if pct >= crit else (YELLOW if pct >= warn else GREEN)


def fmt_gb(gb: float) -> str:
    if gb >= 1024:
        return f"{gb / 1024:.1f}TB"
    return f"{gb:.0f}GB" if gb >= 10 else f"{gb:.1f}GB"


def drive_tile(v: Volume) -> Button:
    if not v.mounted:
        return Button(header=v.name, title="분리됨", sub=v.machine, bg=BG, accent=RED, border=RED)
    return Button(header=v.name, title=fmt_gb(v.free_gb), sub=f"{v.machine} · {fmt_gb(v.total_gb)}",
                  bg=BG, accent=used_color(v.used_pct, 80, 90), ratio=1 - v.used_pct / 100,
                  border=RED if v.used_pct >= 90 else None)


def page_machines(stats: list[MachineStat], now: datetime, mole: dict | None = None,
                  dry: dict | None = None) -> dict[int, Button]:
    """mole: 이름 → MoleStatus, dry: 이름 → dry-run 정보. 칸을 누르면 기기 상세 페이지."""
    mole, dry = mole or {}, dry or {}
    p: dict[int, Button] = {i: Button(bg=BG) for i in range(10)}
    for col, m in enumerate(stats[:4]):
        if not m.online:
            p[col] = Button(header=m.name, title="OFF", sub="연결 안 됨", bg=BG, accent=RED, border=RED)
            p[col + 5] = Button(header=m.name, title="-", sub="", bg=BG, accent=DIM)
            continue
        worst = max(m.cpu / 90 * 85, m.mem_used, m.disk_used)  # CPU 는 순간값이라 조금 느슨하게
        p[col] = Button(
            header=m.name, bg=BG, accent="#c0caf5",
            bars=[
                ("CPU", m.cpu / 100, used_color(m.cpu, 70, 90), f"{m.cpu:.0f}%"),
                ("메모리", m.mem_used / 100, used_color(m.mem_used, 75, 90), f"{m.mem_used:.0f}%"),
                ("디스크", m.disk_used / 100, used_color(m.disk_used, 80, 90), f"{m.disk_used:.0f}%"),
            ],
            sub=(f"건강 {mole[m.name].health} · 가동 {m.uptime_days:.0f}일" if m.name in mole
                 else f"{m.mem_gb:.0f}GB · 가동 {m.uptime_days:.0f}일"),
            border=RED if worst >= 90 else (YELLOW if m.name in mole and mole[m.name].health < 70 else None),
        )
        free = m.disk_free_gb
        p[col + 5] = Button(
            header=f"{m.name} 디스크", title=fmt_gb(free),
            sub=(f"정리 가능 {fmt_gb(dry[m.name]['clean_gb'])}" if dry.get(m.name, {}).get("clean_gb") else "남은 용량"),
            bg=BG, accent=used_color(m.disk_used, 80, 90),
            ratio=1 - m.disk_used / 100, border=RED if m.disk_used >= 90 else None,
        )
    # 오른쪽 열: 외장 드라이브 (머신·갱신 칸 대신)
    for slot, v in zip((4, 9), external_drives(stats)):
        p[slot] = drive_tile(v)
    return p


# ---------- 페이지 5: 뽀모도로 ----------
POMO_RED, POMO_PAUSE = "#f7768e", "#e0af68"


def page_pomodoro(pomo, blink_on: bool) -> dict[int, Button]:
    """setup: 프리셋 10칸 / running·paused: 10칸이 마지막 칸부터 거꾸로 비워짐 / done: 전체 깜빡임."""
    from pomodoro import PRESETS

    p: dict[int, Button] = {}
    if pomo.state == "setup":
        for i, mins in enumerate(PRESETS):
            p[i] = Button(header="뽀모도로" if mins == 25 else "", title=f"{mins}분", sub="누르면 시작",
                          bg="#2a1a22" if mins == 25 else BG, accent=POMO_RED, border=POMO_RED if mins == 25 else None)
        return p
    if pomo.state == "done":
        for i in range(10):
            on = blink_on ^ (i % 2 == 0)  # 체크무늬로 번갈아 깜빡임
            p[i] = Button(title="완료" if i in (4, 5) else "", sub="눌러서 닫기" if i == 5 else "",
                          bg=POMO_RED if on else BG, fg="#16161e" if on else "#ffffff")
        return p
    color = POMO_RED if pomo.state == "running" else POMO_PAUSE
    cells = pomo.fraction() * 10  # 남은 칸 수 (소수)
    for i in range(10):
        f = max(0.0, min(1.0, cells - i))  # 앞칸부터 채워지고, 마지막 칸부터 비워진다
        p[i] = Button(bg="#16161e", fill=f, fill_color=color, fg="#16161e" if f > 0.55 else "#c0caf5")
    # 현재 줄어드는 칸에 남은 분 표시
    cur = min(9, int(cells)) if cells > 0 else 0
    p[cur].title = f"{int(pomo.remaining() // 60) + 1}분" if pomo.state == "running" else "Ⅱ"
    if pomo.state == "paused":  # 일시정지 중: 마지막 칸 = 취소, 나머지 = 계속
        p[9] = Button(header="타이머", title="취소", sub="눌러서 종료", bg="#3a1d24", accent=POMO_RED, border=POMO_RED)
    return p


# ---------- 워크트리 페이지 (작업 현황에서 들어가는 하위 페이지) ----------
def short_name(name: str, limit: int = 16) -> str:
    """칸에 맞게 줄이기: 끝의 날짜(-20261103), 긴 해시(12자 이상 16진수) 제거 후 길면 자르기."""
    import re

    n = re.sub(r"-20\d{6}$", "", name)
    n = re.sub(r"[0-9a-f]{12,}", lambda m: m.group(0)[:6], n)
    return n if len(n) <= limit else n[: limit - 1] + "…"


def page_worktrees(items, armed_path: str | None, armed_action: str | None) -> dict[int, Button]:
    from clock import WT_COLORS

    p: dict[int, Button] = {i: Button(bg=BG) for i in range(10)}
    if items is None:
        p[0] = Button(header="워크트리", title="-", sub="스튜디오 연결 안 됨", bg=BG, accent=RED)
    for i, w in enumerate((items or [])[:10]):
        color = WT_COLORS.get(w.state, DIM)
        info = f"변경 {w.dirty}" if w.dirty else f"앞섬 {w.ahead if w.ahead is not None else '?'}"
        # 맨 위: 프로젝트(저장소) 이름을 밝게 / 가운데: 상태 / 아래: 워크트리 이름 + 변경·앞선 커밋 수
        sub = f"{short_name(w.name, 14)} · {info}"
        if w.path == armed_path:  # 길게 한 번 누름: 확인 대기 (빨강)
            title = "삭제?" if armed_action == "remove" else "총괄 지시?"
            p[i] = Button(header=short_name(w.repo), raw_header=True, header_fg="#16161e", title=title, sub="한 번 더 누르면 실행", bg=RED, fg="#16161e")
            continue
        p[i] = Button(header=short_name(w.repo), raw_header=True, header_fg="#e6e9f5", title=w.state, sub=sub, bg="#1f2233", accent=color,
                      border=color)
    return p


def nav_worktrees(brightness: int) -> dict[int, Button]:
    return {
        10: Button(header="뒤로", title="◀", sub="작업 현황", bg=NAV_BG, accent=DIM),
        11: Button(header="워크트리", title="갱신", sub=f"길게: 밝기 {brightness}", bg=NAV_BG, accent=DIM),
        12: Button(header="다음", title="▶", sub="머신", bg=NAV_BG, accent=DIM),
    }


# ---------- 기기 상세 페이지 (머신 페이지에서 컴퓨터를 눌러 들어감) ----------
def health_color(score: int) -> str:
    return GREEN if score >= 80 else (YELLOW if score >= 60 else RED)


def page_device(m: MachineStat, ms, dry: dict, trash, armed: str | None) -> dict[int, Button]:
    """윗줄: 건강·CPU·메모리·디스크·휴지통 / 아랫줄: CPU 상위 2 + [캐시 정리] [산출물 정리] [휴지통 비우기]."""
    p: dict[int, Button] = {i: Button(bg=BG) for i in range(10)}
    if not m.online:
        p[0] = Button(header=m.name, title="OFF", sub="연결 안 됨", bg=BG, accent=RED, border=RED)
        return p
    if ms:
        p[0] = Button(header=f"{m.name} 건강", title=str(ms.health), sub=ms.health_msg.replace("Restart Recommended", "재시작 권장"),
                      bg=BG, accent=health_color(ms.health), border=health_color(ms.health), ratio=ms.health / 100)
    else:
        p[0] = Button(header=m.name, title="-", sub="Mole 없음", bg=BG, accent=DIM)
    p[1] = Button(header="CPU", title=f"{m.cpu:.0f}%", sub="사용률", bg=BG, accent=used_color(m.cpu, 70, 90), ratio=m.cpu / 100)
    p[2] = Button(header="메모리", title=f"{m.mem_used:.0f}%", sub=f"{m.mem_gb:.0f}GB 중", bg=BG,
                  accent=used_color(m.mem_used, 75, 90), ratio=m.mem_used / 100)
    clean = dry.get("clean_gb")
    p[3] = Button(header="디스크 남음", title=fmt_gb(m.disk_free_gb),
                  sub=f"캐시 정리 가능 {fmt_gb(clean)}" if clean else f"{m.disk_used:.0f}% 사용", bg=BG,
                  accent=used_color(m.disk_used, 80, 90), ratio=1 - m.disk_used / 100)
    if trash:
        p[4] = Button(header="휴지통", title=fmt_gb(trash[1]) if trash[1] >= 0.05 else "비어 있음",
                      sub=f"{trash[0]}개 항목" if trash[0] >= 0 else "Mole 측정값",
                      bg=BG, accent=YELLOW if trash[1] >= 1 else DIM)
    if not ms:
        return p
    for i, (name, cpu) in enumerate(ms.top[:2]):
        alert = any(a.startswith(name) for a in ms.alerts)
        p[5 + i] = Button(header=f"CPU {i + 1}위", title=name, sub=f"{cpu:.0f}%", bg=BG,
                          accent=RED if alert else "#7aa2f7", border=RED if alert else None)
    # 실행 버튼 (길게 두 번)
    if armed == "clean":
        p[7] = Button(header="캐시·로그", title="정리?", sub="길게 한 번 더", bg=RED, fg="#16161e", header_fg="#16161e")
    else:
        if clean is not None:
            csub = fmt_gb(clean)
        else:
            csub = "측정 중…" if dry.get("measuring") else "길게 2번: 정리"
        p[7] = Button(header="캐시·로그", title="정리", sub=csub, bg="#1f2233", accent="#ff9e64", border="#ff9e64")
    if armed == "purge":
        p[8] = Button(header="빌드 산출물", title="정리?", sub="길게 한 번 더", bg=RED, fg="#16161e", header_fg="#16161e")
    else:
        if dry.get("purge_gb") is not None:
            sub = f"{fmt_gb(dry['purge_gb'])} · {dry.get('purge_items', 0)}개"
        else:
            sub = "측정 중…" if dry.get("measuring") else "길게 2번: 정리"
        p[8] = Button(header="빌드 산출물", title="정리", sub=sub, bg="#1f2233", accent="#ff9e64", border="#ff9e64")
    if armed == "trash":
        p[9] = Button(header="휴지통", title="비우기?", sub="길게 한 번 더", bg=RED, fg="#16161e", header_fg="#16161e")
    else:
        tsub = (f"{fmt_gb(trash[1])} · {trash[0]}개" if trash[0] >= 0 else fmt_gb(trash[1])) if trash else "길게 2번: 비우기"
        p[9] = Button(header="휴지통", title="비우기", sub=tsub, bg="#1f2233", accent="#ff9e64", border="#ff9e64")
    return p


def nav_device(brightness: int) -> dict[int, Button]:
    return {
        10: Button(header="뒤로", title="◀", sub="머신", bg=NAV_BG, accent=DIM),
        11: Button(header="기기", title="갱신", sub=f"길게: 밝기 {brightness}", bg=NAV_BG, accent=DIM),
        12: Button(header="다음", title="▶", sub="다음 기기", bg=NAV_BG, accent=DIM),
    }


# ---------- 페이지 6: 주식 히트맵 (HeatTab 연동) ----------
KR_UP, KR_DOWN = (229, 72, 77), (59, 111, 245)  # 한국식: 상승 빨강, 하락 파랑


def heat_color(change: float | None, scale: float = 6.0) -> str:
    """등락률이 클수록 진하게 (±scale% 에서 최대). 주식 ±6%, 환율·원자재·금리 ±1.5%."""
    if change is None:
        return BG
    base, tint = (31, 34, 51), (KR_UP if change >= 0 else KR_DOWN)
    t = 0.25 + 0.75 * min(abs(change) / scale, 1.0) if abs(change) >= 0.02 else 0
    return "#%02x%02x%02x" % tuple(int(b + (c - b) * t) for b, c in zip(base, tint))


def page_market(view: str, quotes) -> dict[int, Button]:
    from market import VIEW_LABEL

    p: dict[int, Button] = {i: Button(bg=BG) for i in range(10)}
    if quotes is None:
        p[0] = Button(header="히트맵", title="-", sub="연결 안 됨", bg=BG, accent=RED)
        return p
    if not quotes:
        p[0] = Button(header=VIEW_LABEL.get(view, ""), title="-", sub="config 에 종목 추가", bg=BG, accent=DIM)
        return p
    for i, q in enumerate(quotes[:10]):
        if q.value is not None:  # 지표: 값을 크게, 등락을 아래에
            title, sub = q.value, q.note or ""
        else:
            title, sub = ("-" if q.change is None else f"{q.change:+.2f}%"), q.price
        p[i] = Button(header=q.name, raw_header=True, header_fg="#ffffff", title=title, sub=sub,
                      bg=heat_color(q.change, 1.5 if q.value is not None else 6.0), fg="#ffffff")
    return p
