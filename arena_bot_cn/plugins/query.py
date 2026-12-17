import asyncio
import json
import statistics
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager

from nonebot import get_driver, on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent, MessageSegment
from nonebot.params import CommandArg
from nonebot.log import logger
from nonebot.exception import FinishedException

from arena_bot_cn.chart_fonts import CHART_FONT_PATH
from arena_bot_cn.plugins.bind_account import _fuzzy_find_bindings, _find_binding_by_game_id, _get_bindings_for_qq
from arena_bot_cn.storage import atomic_write_json

try:
    from zoneinfo import ZoneInfo
    CUTOFF_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - fallback when tzdata is unavailable
    CUTOFF_TZ = timezone(timedelta(hours=8))

try:
    from nonebot_plugin_apscheduler import scheduler as _apscheduler
except Exception as e:  # optional: tests import without an initialized driver
    _apscheduler = None
    logger.warning(f"nonebot-plugin-apscheduler 不可用，分数线定时抓取已禁用: {e}")

DATA_DIR = Path(__file__).parent.parent.parent / "data" / "arena_bot_cn"
DATA_DIR.mkdir(parents=True, exist_ok=True)

CACHE_TTL = 600  # 10-minutes disk cache TTL for the latest underground arena season
MAX_CONCURRENT = 20  # max parallel API requests
MAX_PLAYER_PAGES = 20  # pages to search when looking up a player
PAGE_SIZE = 25  # players per page in the Blizzard API

CUTOFF_HISTORY_FILENAME = "cutoff_history.json"
CUTOFF_TIME_FMT = "%Y-%m-%d %H:%M:%S"  # wall time in CUTOFF_TZ
CUTOFF_SNAPSHOT_INTERVAL = 3600  # seconds between two recorded snapshots
# 18 plotted points at the 6-hour tier span ~4.5 days, i.e. ~110 hourly
# snapshots. 120 keeps that view plus a little slack, and the oldest entry
# is retained as the season anchor for the "较首次" comparison.
MAX_CUTOFF_SNAPSHOTS = 120

# Trend chart sampling: only two tiers, 1 hour and 6 hours. Every plotted
# point is labelled with its score, so the view is capped at a point count
# that keeps those labels from overlapping.
TREND_MAX_LABELED_POINTS = 18

_mem_cache: dict[tuple, tuple[float, list]] = {}  # (mode, season_id, page) -> (timestamp, players)
_mem_cache_lock = threading.Lock()

_cutoff_history_cache: dict | None = None
_cutoff_history_lock = threading.Lock()

# Bounds concurrent Blizzard API requests across every season that is being
# backfilled at once (e.g. a career query warming up all 18 seasons). One
# semaphore per event loop, since asyncio.Semaphore binds to the loop that
# first uses it (tests run each case on a fresh loop).
_api_semaphores: dict[object, asyncio.Semaphore] = {}
_api_semaphores_lock = threading.Lock()


def _get_api_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    with _api_semaphores_lock:
        sem = _api_semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(MAX_CONCURRENT)
            _api_semaphores[loop] = sem
        return sem


def _resolve_rank_player_input(token: str, qq: str) -> tuple[list[str], bool]:
    """Resolve a player token to game IDs for rank/legacy search.

    Exact match (own binding) -> fuzzy match (own bindings) -> raw token fallback.
    Returns (game_ids, from_binding) where from_binding is True if any binding was matched.
    """
    token = token.strip()
    if not token:
        return [], False

    token_lower = token.lower()

    # Exact match — only if it's the user's own binding
    exact = _find_binding_by_game_id(token_lower)
    if exact is not None and exact["qq"] == qq:
        return [exact["name"]], True

    # Fuzzy match: token is a substring of the user's own game_ids
    fuzzy = _fuzzy_find_bindings(token, qq)
    if fuzzy:
        # Deduplicate by display name
        seen = set()
        result = []
        for b in fuzzy:
            if b["name"] not in seen:
                seen.add(b["name"])
                result.append(b["name"])
        return result, True

    # Fallback: search API with raw token
    return [token], False


def _extract_at_name(raw_message: Message) -> str | None:
    """If the message contains an @mention, return the mentioned QQ's first binding name.
    Returns None if no @mention or the mentioned user has no bindings."""
    for seg in raw_message:
        if seg.type == "at":
            at_qq = seg.data.get("qq")
            if at_qq:
                bindings = _get_bindings_for_qq(at_qq)
                if bindings:
                    return bindings[0]["name"]
            break
    return None


arena_cmd = on_command("查竞技场", aliases={"查询竞技场", "rank", "new"}, priority=10, block=True)
old_arena_cmd = on_command("查旧竞技场", aliases={"查询旧竞技场", "legacy", "old"}, priority=10, block=True)
career_cmd = on_command("生涯", aliases={"career"}, priority=10, block=True)
tutorial_cmd = on_command("tutorial", aliases={"教程", "帮助", "help", "指引"}, priority=10, block=True)
cutoff_cmd = on_command("分数线", aliases={"cutoff", "cutoffs"}, priority=10, block=True)
cutoff_trend_cmd = on_command("分数线趋势", aliases={"分数线走势", "cutofftrend"}, priority=10, block=True)

TUTORIAL_TEXT = """【竞技场查询 Bot 使用指引】

地下竞技场（查竞技场 / rank / new）  赛季：1~10，别名：最新、上赛季
  查竞技场                   → 最新赛季前10名
  查竞技场 6                → 第6赛季前10名
  查竞技场 100              → 最新赛季前100名
  查竞技场 5 50             → 第5赛季前50名
  查竞技场 玩家名           → 查询玩家排名（支持模糊匹配）
  查竞技场 6 玩家名         → 指定赛季查询玩家
  查竞技场 A,B,C            → 多ID查询（, 或 ，分隔）

旧版竞技场（查旧竞技场 / legacy / old）  赛季：49~56，别名：最新、上赛季、默认
  同上用法，赛季范围不同。

分数线（分数线 / cutoff / cutoffs）
  分数线 [赛季]              → 前10/25/50/100/500分数线（默认最新，赛季 1~10）
  分数线 5                  → 第5赛季分数线
  分数线趋势 [1h|6h]         → 当前赛季分数线走势（别名：分数线走势）
                            → 每小时自动抓取最新数据；1小时/6小时两档，每个点标分数
                            → 不写档位时自动选；点太密时只画最近一段
  分数线趋势 6h              → 当前赛季、6小时档
                            → 至少需要 2 个快照

玩家生涯（生涯 / career）
  生涯 玩家名               → 所有赛季排名记录 + 前100名次达成统计

账号绑定（账号绑定 / bind）
  账号绑定                   → 列出已绑定账号
  账号绑定 游戏ID            → 绑定账号
  账号绑定 删除 游戏ID       → 解除绑定
  注意：同一游戏ID只能被一个QQ绑定。

战绩记录（战绩上传 / 战绩列表 / 战绩分布 / 胜场分布 / 分数查询 / 分数曲线 / 与菜逼PK / PK / 删除 / 修改 / 插入 / 归档 / 历史 / 清空 / 删除归档）
  战绩上传 [游戏ID] 职业 胜场 [负场] [职业 胜场 [负场] ...]
                            → 上传多轮战绩（单次最多30轮）
                            → 胜场0~11：负场可省略（默认=3）；胜场12：必须填写负场(0/1/2)
  战绩上传 法 7 牧 12 1 猎 5 → 一次性上传3轮
  战绩列表 [游戏ID]            → 查看任意玩家战绩记录（别名：战绩查询、盒战绩）
  战绩分布 [游戏ID]            → 职业分布柱状图
  胜场分布 [游戏ID]            → 胜场数（0~12）分布柱状图
  分数查询 [游戏ID]            → 当前轮次、分数与两种均胜（别名：盒分数）
  分数曲线 [游戏ID]            → 分数、纯均胜、旧版均胜随轮次变化（双纵轴；别名：曲线）
  与菜逼PK [玩家ID]            → 与敲可爱丨谜亚星比较战绩，计算超越所需胜场
  PK A B                    → A追赶B的最新赛季成绩（A、B为游戏ID）
  PK B                      → 以你的第一个绑定账号作为A，追赶B
  删除战绩 [游戏ID] 轮次…     → 删除指定轮次（仅限自己的绑定账号）
  修改战绩 [游戏ID] 轮次 职业 胜场 [负场] [轮次 职业 胜场 [负场] ...]
                            → 修改指定轮次的职业与胜负场（仅限自己的绑定账号）
                            → 胜场0~11时负场固定为3，无需填写；胜场12：必须填写负场(0/1/2)
  修改战绩 1 法 7 2 牧 12 1  → 将第1轮改为法师7胜，第2轮改为牧师12胜1负
  插入战绩 [游戏ID] 轮次 职业 胜场 [负场]
                            → 在指定轮次插入一轮新战绩，原轮次及之后顺延（仅限自己的绑定账号）
                            → 每次只能插入一轮；轮次可填1~当前轮次+1（+1表示追加到末尾）
                            → 胜场0~11时负场可省略（默认=3）；胜场12：必须填写负场(0/1/2)
  插入战绩 2 法 7            → 插入为新的第2轮
  归档战绩 [游戏ID] 赛季名    → 把当前战绩保存为该赛季的快照（别名：保存战绩）
                            → 不改变当前战绩；同名赛季会直接覆盖
  归档战绩 第10赛季          → 归档到你的第一个绑定账号
  历史战绩 [游戏ID] [序号]    → 查看历史归档（别名：往期战绩、赛季战绩）
                            → 序号 1 为最近一次归档；列表显示最近10个，任意序号可查明细
  删除归档 [游戏ID] 序号…     → 删除指定归档（别名：删除历史，仅限自己的绑定账号）
  清空战绩 [游戏ID]           → 清空当前战绩（历史归档不受影响）

  均胜说明：纯均胜 = 总胜场 / 总轮数；旧版均胜按旧版竞技场排名算法（EMA）计算。

复盘录像公告板（上传复盘 / 复盘清单 / 完成复盘 / 删除复盘）
  上传复盘 学员 [复盘人] 职业 [N局] → 登记一条待复盘录像（局数省略默认1局）
                            → 复盘人可留空，复盘结束后再补填
                            → 职业支持别名（死骑=死亡骑士、法=法师…）
  复盘清单 [历史]             → 查看待复盘录像；加「历史」查看已完成记录
  完成复盘 序号 [序号...] [复盘人]
                            → 标记为已完成（保留历史），可顺便补填复盘人（可批量）
  删除复盘 序号 [序号...]      → 删除登记错误的待复盘记录（可批量）

提示：查竞技场 / 查旧竞技场 / 生涯 / 战绩列表 / 战绩分布 / 胜场分布 / 分数查询
/ 分数曲线 / 历史战绩 / 与菜逼PK 均支持 @某人 以对方首个绑定账号作为输入；玩家名支持模糊匹配（绑定
账号子串匹配 + 榜单全量搜索）；多ID以逗号分隔；数字参数默认为排名上限。"""

ALL_NEW_SEASONS = [str(i) for i in range(1, 11)]  # 1-10
ALL_OLD_SEASONS = [str(i) for i in range(49, 57)]  # 49-56

_latest_new = max(ALL_NEW_SEASONS, key=int)
_latest_old = max(ALL_OLD_SEASONS, key=int)

SEASON_ALIASES = {
    "最新": _latest_new,
    "上赛季": str(int(_latest_new) - 1),
    "默认": _latest_new,
}

OLD_SEASON_ALIASES = {
    "默认": _latest_old,
    "最新": _latest_old,
    "上赛季": str(int(_latest_old) - 1),
}


def _cache_path(mode: str, season_id: str, page: int) -> Path:
    d = DATA_DIR / mode / f"season_{season_id}"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"page_{page}.json"


def _load_cache(path: Path, ttl: int | None = None) -> list | None:
    cache_key = _path_to_cache_key(path)

    with _mem_cache_lock:
        if cache_key and cache_key in _mem_cache:
            ts, data = _mem_cache[cache_key]
            if ttl is None or time.time() - ts < ttl:
                return data
            del _mem_cache[cache_key]

    if not path.exists():
        return None
    try:
        mtime = path.stat().st_mtime
        if ttl is not None and time.time() - mtime > ttl:
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if cache_key:
            with _mem_cache_lock:
                _mem_cache[cache_key] = (time.time(), data)
        return data
    except Exception:
        return None


def _save_cache(path: Path, players: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(players, f, ensure_ascii=False, indent=2)
    cache_key = _path_to_cache_key(path)
    if cache_key:
        with _mem_cache_lock:
            _mem_cache[cache_key] = (time.time(), players)


def _path_to_cache_key(path: Path) -> tuple | None:
    try:
        season_dir = path.parent.name  # "season_6"
        mode = path.parent.parent.name  # "undergroundarena"
        page = int(path.stem.split("_")[1])  # "page_1" -> 1
        season_id = season_dir.split("_", 1)[1]
        return (mode, season_id, page)
    except (IndexError, ValueError):
        return None


def _season_total_path(mode: str, season_id: str) -> Path:
    return _cache_path(mode, season_id, 1).parent / "_total.json"


def _load_season_total(mode: str, season_id: str) -> int | None:
    """Read the API-reported total player count for a season, if recorded."""
    path = _season_total_path(mode, season_id)
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        total = data.get("total")
        return total if isinstance(total, int) and total > 0 else None
    except Exception:
        return None


def _save_season_total(mode: str, season_id: str, total: int):
    path = _season_total_path(mode, season_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"total": total}, f, ensure_ascii=False, indent=2)


def _find_player_in_page(players: list, player_name: str) -> dict | None:
    """Search for a player by exact name match first, then substring match."""
    name_lower = player_name.lower()
    # Exact match first
    for p in players:
        tag = p.get("battle_tag", "")
        if tag.split("#")[0].lower() == name_lower:
            return p
    # Substring match
    for p in players:
        tag = p.get("battle_tag", "")
        if name_lower in tag.split("#")[0].lower():
            return p
    return None


def _find_all_players_in_page(players: list, player_name: str) -> list[dict]:
    """Return ALL players whose name contains player_name (case-insensitive substring)."""
    name_lower = player_name.lower()
    result = []
    for p in players:
        tag = p.get("battle_tag", "")
        if name_lower in tag.split("#")[0].lower():
            result.append(p)
    return result


def _resolve_cache_ttl(mode: str, season_id: str) -> int | None:
    if mode == "undergroundarena" and season_id == SEASON_ALIASES["默认"]:
        return CACHE_TTL
    return None


async def _search_player_in_season(mode: str, season_id: str, player_name: str) -> dict | None:
    """Fetch pages one at a time, searching for a player. Stops on first match."""
    ttl = _resolve_cache_ttl(mode, season_id)
    async with httpx.AsyncClient() as client:
        for page in range(1, MAX_PLAYER_PAGES + 1):
            cache_path = _cache_path(mode, season_id, page)
            players = _load_cache(cache_path, ttl=ttl)

            if players is None:
                players = await _fetch_page_from_api(client, mode, season_id, page)
                if players:
                    await asyncio.to_thread(_save_cache, cache_path, players)
                else:
                    return None

            match = _find_player_in_page(players, player_name)
            if match:
                return match

    return None


async def _search_all_players_in_season(mode: str, season_id: str, player_name: str) -> list[dict]:
    """Scan ALL pages, collecting every player whose name contains player_name."""
    ttl = _resolve_cache_ttl(mode, season_id)
    all_matches: list[dict] = []
    async with httpx.AsyncClient() as client:
        for page in range(1, MAX_PLAYER_PAGES + 1):
            cache_path = _cache_path(mode, season_id, page)
            players = _load_cache(cache_path, ttl=ttl)

            if players is None:
                players = await _fetch_page_from_api(client, mode, season_id, page)
                if players:
                    await asyncio.to_thread(_save_cache, cache_path, players)
                else:
                    break

            matches = _find_all_players_in_page(players, player_name)
            all_matches.extend(matches)

    return all_matches


def _should_cache(mode: str, season_id: str) -> bool:
    return True


def _comma_split(s: str | None) -> list[str]:
    if not s:
        return []
    return [n.strip() for n in s.replace("，", ",").split(",") if n.strip()]


def parse_args(user_input: str, is_old: bool = False):
    parts = user_input.split()
    default_season = _latest_old if is_old else _latest_new
    default_name = "56" if is_old else "最新赛季"
    default_limit = 10
    player_names: list[str] = []

    if not parts:
        return default_season, default_limit, default_name, player_names

    # 单数字：视为赛季ID；不在合法赛季范围则视为排名上限
    if len(parts) == 1 and parts[0].isdigit():
        num = int(parts[0])
        if is_old and int(min(ALL_OLD_SEASONS)) <= num <= int(_latest_old):
            return str(num), default_limit, str(num), player_names
        if not is_old and 1 <= num <= int(_latest_new):
            return str(num), default_limit, str(num), player_names
        # 数字不在赛季范围 -> 视为排名上限（如 rank 100 = 最新赛季前100名）
        return default_season, max(1, num), default_name, player_names

    # 单参数非数字：赛季别名 -> 赛季，否则视为玩家名
    if len(parts) == 1:
        aliases = OLD_SEASON_ALIASES if is_old else SEASON_ALIASES
        if parts[0] in aliases:
            sid = aliases[parts[0]]
            return sid, default_limit, parts[0], player_names
        # 不是合法赛季参数，视为玩家名
        return default_season, default_limit, default_name, _comma_split(parts[0])

    limit = default_limit
    # 最后一个参数为数字 -> 排名上限；否则视为玩家名
    if parts[-1].isdigit():
        limit = max(1, int(parts[-1]))
        season_parts = parts[:-1]
    else:
        player_names = _comma_split(parts[-1])
        season_parts = parts[:-1]

    season_key = " ".join(season_parts).strip().upper()

    if not season_key:
        return default_season, limit, default_name, player_names

    if is_old:
        season_id = OLD_SEASON_ALIASES.get(season_key)
        season_name = season_key
        if not season_id:
            if season_key.isdigit() and int(min(ALL_OLD_SEASONS)) <= int(season_key) <= int(_latest_old):
                season_id = season_key
            else:
                season_id = None
    else:
        season_id = SEASON_ALIASES.get(season_key)
        season_name = season_key
        if not season_id:
            if season_key.isdigit() and 1 <= int(season_key) <= int(_latest_new):
                season_id = season_key
            else:
                season_id = None

    return season_id, limit, season_name, player_names


async def _fetch_page_raw(client: httpx.AsyncClient, mode: str, season_id: str, page: int) -> dict:
    api_url = (
        f"https://webapi.blizzard.cn/hs-rank-api-server/api/game/ranks"
        f"?page={page}&page_size={PAGE_SIZE}&mode_name={mode}&season_id={season_id}"
    )
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://hs.blizzard.cn/",
    }
    response = await client.get(api_url, headers=headers, timeout=10.0)
    return response.json().get("data") or {}


async def _fetch_page_from_api(client: httpx.AsyncClient, mode: str, season_id: str, page: int) -> list:
    return (await _fetch_page_raw(client, mode, season_id, page)).get("list", [])


async def _refresh_full_season(mode: str, season_id: str) -> list[dict]:
    """Fetch every page of a season, overwriting the disk cache.

    A past season's data is immutable, but a cache captured while the season was still
    live can be incomplete (e.g. only a handful of players on page 1). Once we know the
    season's true total, we re-fetch all pages so the cache reflects the final leaderboard.
    Returns all players in rank order.
    """
    async def _fetch_one(page: int) -> tuple[int, list, int]:
        async with _get_api_semaphore():
            async with httpx.AsyncClient() as client:
                data = await _fetch_page_raw(client, mode, season_id, page)
        return page, data.get("list", []), data.get("total", 0)

    results = await asyncio.gather(*[_fetch_one(p) for p in range(1, MAX_PLAYER_PAGES + 1)])

    total = 0
    by_page: dict[int, list] = {}
    for page, players, t in results:
        if t:
            total = t
        by_page[page] = players
        if players:
            await asyncio.to_thread(_save_cache, _cache_path(mode, season_id, page), players)

    if total:
        await asyncio.to_thread(_save_season_total, mode, season_id, total)

    all_players: list[dict] = []
    for page in range(1, MAX_PLAYER_PAGES + 1):
        all_players.extend(by_page.get(page, []))
    return all_players


async def _fetch_all_pages(mode: str, season_id: str, pages_needed: int, use_cache: bool, ttl: int | None = None) -> list:
    # Finalized (non-TTL) seasons are immutable. If we recorded the API's total player
    # count, verify the cache is complete and re-fetch it in full when it is not.
    if use_cache and ttl is None:
        total = _load_season_total(mode, season_id)
        if total is not None:
            cached_all = await _get_cached_season_all(mode, season_id)
            if len(cached_all) < total:
                return await _refresh_full_season(mode, season_id)
            return cached_all

    all_players: list[dict] = []
    uncached_pages: list[int] = []

    for page in range(1, pages_needed + 1):
        if use_cache:
            players = _load_cache(_cache_path(mode, season_id, page), ttl)
        else:
            players = None

        if players is not None:
            all_players.extend(players)
        else:
            uncached_pages.append(page)

    if uncached_pages:
        async def _fetch_one(page: int):
            async with _get_api_semaphore():
                async with httpx.AsyncClient() as client:
                    players = await _fetch_page_from_api(client, mode, season_id, page)
                if players and use_cache:
                    await asyncio.to_thread(
                        _save_cache, _cache_path(mode, season_id, page), players
                    )
                return players

        results = await asyncio.gather(*[_fetch_one(p) for p in uncached_pages])
        for players in results:
            if players:
                all_players.extend(players)

    return all_players


async def _get_cached_season_all(mode: str, season_id: str) -> list[dict]:
    cache_dir = DATA_DIR / mode / f"season_{season_id}"
    if not cache_dir.exists():
        return []

    page_files = sorted(
        cache_dir.glob("page_*.json"),
        key=lambda p: int(p.stem.split("_")[1]),
    )
    if not page_files:
        return []

    tasks = [asyncio.to_thread(_load_cache, f, None) for f in page_files]
    results = await asyncio.gather(*tasks)

    all_players: list[dict] = []
    for players in results:
        if players:
            all_players.extend(players)
    return all_players


async def _fetch_season_total(mode: str, season_id: str) -> int | None:
    """Discover a season's total player count from the API (one lightweight request)."""
    try:
        async with httpx.AsyncClient() as client:
            data = await _fetch_page_raw(client, mode, season_id, 1)
        total = data.get("total")
        return total if isinstance(total, int) and total > 0 else None
    except Exception:
        return None


async def _ensure_season_complete(mode: str, season_id: str) -> list[dict]:
    """Return a season's full leaderboard, backfilling from the API if missing/incomplete.

    The latest (still-live) season is fetched TTL-aware and never freezes a total; past
    (finalized) seasons discover their true total and re-fetch in full when the cache is
    short, so a clean deployment self-heals on first use.
    """
    ttl = _resolve_cache_ttl(mode, season_id)
    if ttl is not None:
        # Live season — fetch current pages; don't freeze a total that is still growing.
        return await _fetch_all_pages(mode, season_id, MAX_PLAYER_PAGES, use_cache=True, ttl=ttl)

    total = _load_season_total(mode, season_id)
    cached = await _get_cached_season_all(mode, season_id)
    if total is None:
        total = await _fetch_season_total(mode, season_id)
    if total is not None and len(cached) < total:
        return await _refresh_full_season(mode, season_id)
    return cached


def _rank_prefix(position: int) -> str:
    if position <= 10:                                                                                                                             
        return f"[第{position}] "                                                                                                                                                                                        
    if position <= 25:                                                                                                                                                                                                   
        return "[前25] "                                                                                                                                                                                                 
    if position <= 50:                                                                                                                                                                                                   
        return "[前50] "                                                                                                                                                                                                 
    if position <= 100:                                                                                                                                                                                                  
        return "[前100] "
    return " " * 11


def _season_display(season_name: str) -> str:
    """Format season name: numeric → '第X赛季', alias → as-is."""
    if season_name.isdigit():
        return f"第{season_name}赛季"
    return season_name


def _career_stats_lines(records: list[dict]) -> list[str]:
    """统计前100各名次区间的达成次数。

    第1~10名按独立名次统计；11-25、26-50、51-100按区间统计。
    """
    top10 = {pos: 0 for pos in range(1, 11)}
    ranges = {"11-25": 0, "26-50": 0, "51-100": 0}

    for r in records:
        pos = r.get("position", 0)
        if not isinstance(pos, int) or pos < 1:
            continue
        if pos <= 10:
            top10[pos] += 1
        elif pos <= 25:
            ranges["11-25"] += 1
        elif pos <= 50:
            ranges["26-50"] += 1
        elif pos <= 100:
            ranges["51-100"] += 1

    top10_emoji = {1: "🏆", 2: "🥈", 3: "🥉"}
    range_emoji = {"11-25": "🔥", "26-50": "💪", "51-100": "🌱"}

    lines = [
        f"{top10_emoji.get(pos, '⭐')} 第{pos}名：{count}次"
        for pos, count in top10.items() if count
    ]
    lines.extend(
        f"{range_emoji[label]} 第{label}名：{count}次"
        for label, count in ranges.items() if count
    )
    return lines


async def query_career(matcher, player_id: str):
    # 并发获取所有赛季数据：旧版 49-56 + 新版 1-10。
    # 用 _ensure_season_complete 补齐缺失/残缺的赛季，空环境首查即可自愈。
    old_tasks = [_ensure_season_complete("arena", sid) for sid in ALL_OLD_SEASONS]
    new_tasks = [_ensure_season_complete("undergroundarena", sid) for sid in ALL_NEW_SEASONS]

    try:
        old_results = await asyncio.gather(*old_tasks)
        new_results = await asyncio.gather(*new_tasks)
    except httpx.TimeoutException:
        await matcher.finish("⏳ 请求官方接口超时，请稍后再试。")
    except Exception as e:
        logger.error(f"生涯查询报错: {e}")
        await matcher.finish("❌ 查询发生未知错误，请联系管理员。")

    records: list[dict] = []

    for season_id, players in zip(ALL_OLD_SEASONS, old_results):
        for player in players:
            tag = player.get("battle_tag", "")
            if tag.split("#")[0].lower() == player_id.lower():
                records.append({
                    "mode": "旧版",
                    "season": season_id,
                    "position": player.get("position", 0),
                    "score": player.get("score", 0),
                })

    for season_id, players in zip(ALL_NEW_SEASONS, new_results):
        for player in players:
            tag = player.get("battle_tag", "")
            if tag.split("#")[0].lower() == player_id.lower():
                records.append({
                    "mode": "地下",
                    "season": season_id,
                    "position": player.get("position", 0),
                    "score": player.get("score", 0),
                })

    if not records:
        await matcher.finish(f"未找到玩家【{player_id}】的榜单记录。")

    # 按时间排序（从旧到新）：旧版 49-56 -> 新版 1-10
    def sort_key(r: dict) -> tuple:
        if r["mode"] == "旧版":
            return (0, int(r["season"]))
        return (1, int(r["season"]))

    records.sort(key=sort_key)

    lines = [f"玩家【{player_id}】的竞技场生涯记录"]
    for r in records:
        prefix = _rank_prefix(r["position"])
        lines.append(f"{prefix}{r['mode']} S{r['season']} - 第{r['position']}名 - {r['score']}")

    stats = _career_stats_lines(records)
    lines.append("")
    lines.append("【名次统计】")
    lines.extend(stats if stats else ["暂无前100名记录"])

    reply_text = "\n".join(lines)
    await matcher.finish(reply_text)


async def query_arena(matcher, mode: str, season_id: str, limit: int, season_name: str, player_names: list[str] = None, qq: str = ""):
    use_cache = _should_cache(mode, season_id)
    cache_ttl = _resolve_cache_ttl(mode, season_id)
    mode_display = "地下竞技场" if mode == "undergroundarena" else "旧版竞技场"

    try:
        if player_names:
            # Resolve each name through bindings.
            # - Exact binding match → search for the resolved name exactly (find-one)
            # - Fuzzy binding match → search original token as substring (find-all)
            # - No binding match → search original token as substring (find-all)
            exact_search_ids: list[str] = []
            raw_fallback_tokens: list[str] = []
            seen = set()

            for name in player_names:
                ids, from_binding = _resolve_rank_player_input(name, qq)
                name_lower = name.strip().lower()

                if from_binding and all(rid.lower() == name_lower for rid in ids):
                    # Exact binding match — search for resolved names exactly
                    for rid in ids:
                        if rid.lower() not in seen:
                            seen.add(rid.lower())
                            exact_search_ids.append(rid)
                else:
                    # Fuzzy or no match — use original token for find-all
                    token = name.strip()
                    if token and token.lower() not in seen:
                        seen.add(token.lower())
                        raw_fallback_tokens.append(token)

            # Collect results
            all_results: list[dict] = []
            errors: list[str] = []

            for sid in exact_search_ids:
                player = await _search_player_in_season(mode, season_id, sid)
                if player:
                    all_results.append(player)
                else:
                    errors.append(sid)

            for token in raw_fallback_tokens:
                players = await _search_all_players_in_season(mode, season_id, token)
                if players:
                    all_results.extend(players)
                else:
                    errors.append(token)

            # Output
            if len(all_results) == 1 and not errors:
                # Single result — compact format
                player = all_results[0]
                rank = player.get("position", 0)
                score = player.get("score", 0)
                tag = player.get("battle_tag", "")
                display_name = tag.split("#")[0]
                reply = (
                    f"国服{mode_display}{_season_display(season_name)}榜单 - 玩家【{display_name}】\n"
                    f"第{rank}名 - {display_name} - {score}"
                )
                await matcher.finish(reply)
            elif not all_results and errors:
                if len(errors) == 1:
                    await matcher.finish(
                        f"在国服{mode_display}{_season_display(season_name)}中未找到玩家【{errors[0]}】。"
                    )
                else:
                    lines = [f"国服{mode_display}{_season_display(season_name)}榜单"]
                    for err_name in errors:
                        lines.append(f"未找到【{err_name}】的排名记录。")
                    await matcher.finish("\n".join(lines))
            else:
                lines = [f"国服{mode_display}{_season_display(season_name)}榜单"]
                for i, player in enumerate(all_results):
                    rank = player.get("position", 0)
                    name = player.get("battle_tag", "隐藏玩家").split("#")[0]
                    score = player.get("score", 0)
                    lines.append(f"第{rank}名 - {name} - {score}")

                for err_name in errors:
                    lines.append(f"未找到【{err_name}】的排名记录。")

                reply_text = "\n".join(lines)
                await matcher.finish(reply_text)
        else:
            pages_needed = (limit + 24) // 25
            all_players = await _fetch_all_pages(mode, season_id, pages_needed, use_cache, cache_ttl)

            if not all_players:
                await matcher.finish(f"未查询到{_season_display(season_name)}的榜单数据。")

            display = all_players[:limit]

            lines = [f"国服{mode_display}{_season_display(season_name)}榜单 (1-{len(display)}名)"]
            for player in display:
                rank = player.get("position", 0)
                name = player.get("battle_tag", "隐藏玩家").split("#")[0]
                score = player.get("score", 0)
                lines.append(f"{rank} - {name} - {score}")

            reply_text = "\n".join(lines)
            await matcher.finish(reply_text)

    except FinishedException:
        raise
    except httpx.TimeoutException:
        await matcher.finish("⏳ 请求官方接口超时，请稍后再试。")
    except Exception as e:
        logger.error(f"竞技场查询报错: {e}")
        await matcher.finish("❌ 查询发生未知错误，请联系管理员。")


@arena_cmd.handle()
async def handle_arena_rank(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()

    at_name = _extract_at_name(args)
    if at_name:
        user_input = at_name
    elif not user_input:
        bindings = _get_bindings_for_qq(event.get_user_id())
        if bindings:
            user_input = bindings[0]["name"]

    season_id, limit, season_name, player_names = parse_args(user_input, is_old=False)

    if not season_id:
        await arena_cmd.finish("未找到对应的赛季参数，请尝试输入如：查竞技场 最新")

    await query_arena(arena_cmd, "undergroundarena", season_id, limit, season_name, player_names, event.get_user_id())


@old_arena_cmd.handle()
async def handle_old_arena_rank(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()

    at_name = _extract_at_name(args)
    if at_name:
        user_input = at_name

    season_id, limit, season_name, player_names = parse_args(user_input, is_old=True)

    if not season_id:
        await old_arena_cmd.finish("未找到对应的赛季参数，旧版竞技场赛季范围为 49~56")

    await query_arena(old_arena_cmd, "arena", season_id, limit, season_name, player_names, event.get_user_id())


@career_cmd.handle()
async def handle_career(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()

    at_name = _extract_at_name(args)
    if at_name:
        user_input = at_name
    elif not user_input:
        bindings = _get_bindings_for_qq(event.get_user_id())
        if bindings:
            user_input = bindings[0]["name"]

    if not user_input:
        await career_cmd.finish("请输入玩家ID，如：生涯 玩家名")

    await query_career(career_cmd, user_input)


@tutorial_cmd.handle()
async def handle_tutorial(event: MessageEvent, args: Message = CommandArg()):
    await tutorial_cmd.finish(TUTORIAL_TEXT)


CUTOFF_RANKS = [10, 25, 50, 100, 500]
CUTOFF_PAGES = (max(CUTOFF_RANKS) + 24) // 25  # 20 pages for rank 500


def _load_cutoff_history() -> dict:
    global _cutoff_history_cache
    with _cutoff_history_lock:
        if _cutoff_history_cache is not None:
            return _cutoff_history_cache

    path = DATA_DIR / CUTOFF_HISTORY_FILENAME
    if not path.exists():
        data = {}
    else:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}

    with _cutoff_history_lock:
        if _cutoff_history_cache is None:
            _cutoff_history_cache = data
        return _cutoff_history_cache


def _save_cutoff_history(data: dict) -> None:
    global _cutoff_history_cache
    atomic_write_json(DATA_DIR / CUTOFF_HISTORY_FILENAME, data)
    with _cutoff_history_lock:
        _cutoff_history_cache = data


def _extract_cutoff_scores(players: list[dict]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for rank in CUTOFF_RANKS:
        if rank <= len(players):
            scores[str(rank)] = players[rank - 1].get("score", 0)
    return scores


def _parse_cutoff_ts(ts) -> datetime | None:
    try:
        return datetime.strptime(str(ts), CUTOFF_TIME_FMT).replace(tzinfo=CUTOFF_TZ)
    except (TypeError, ValueError):
        return None


def _record_cutoff_snapshot(
    mode: str,
    season_id: str,
    scores: dict[str, float],
    now: float | None = None,
    force: bool = False,
) -> bool:
    """Record one snapshot for a live season, at most once per interval."""
    if not scores:
        return False
    if _resolve_cache_ttl(mode, season_id) is None:
        # Only the live season changes; finalized seasons need no history.
        return False

    now = time.time() if now is None else now
    data = _load_cutoff_history()
    entries = data.setdefault(mode, {}).setdefault(season_id, [])
    entry = {
        "ts": datetime.fromtimestamp(now, CUTOFF_TZ).strftime(CUTOFF_TIME_FMT),
        "scores": {str(k): v for k, v in scores.items()},
    }

    last_dt = _parse_cutoff_ts(entries[-1].get("ts", "")) if entries else None
    if entries:
        if last_dt is not None and force and int(now // 3600) == int(last_dt.timestamp() // 3600):
            # The hourly job replaces a query-triggered snapshot from the
            # same hour, so the scheduled value is the fresh one.
            entries[-1] = entry
            _save_cutoff_history(data)
            return True
        if last_dt is not None and not force and now - last_dt.timestamp() < CUTOFF_SNAPSHOT_INTERVAL:
            return False

    entries.append(entry)
    if len(entries) > MAX_CUTOFF_SNAPSHOTS:
        # Keep the oldest snapshot as the season anchor, plus the recent
        # window the trend chart can actually use.
        entries[:] = [entries[0]] + entries[-(MAX_CUTOFF_SNAPSHOTS - 1):]
    _save_cutoff_history(data)
    return True


def _latest_snapshot_age(mode: str, season_id: str) -> float | None:
    entries = _load_cutoff_history().get(mode, {}).get(season_id, [])
    if not entries:
        return None
    last_dt = _parse_cutoff_ts(entries[-1].get("ts", ""))
    if last_dt is None:
        return None
    return max(0.0, time.time() - last_dt.timestamp())


async def _refresh_latest_cutoff_snapshot(force: bool = False) -> bool:
    """Record a fresh cutoff snapshot if the latest one is stale.

    分数线趋势 calls this so that after a restart (even one that lost some
    snapshots) the chart still gets the current leaderboard data.
    """
    mode = "undergroundarena"
    season_id = _latest_new
    if not force:
        age = _latest_snapshot_age(mode, season_id)
        if age is not None and age < CUTOFF_SNAPSHOT_INTERVAL:
            return True

    try:
        players = await _fetch_all_pages(
            mode,
            season_id,
            CUTOFF_PAGES,
            use_cache=True,
            # The hourly job bypasses the cache so it records the newly
            # published leaderboard, and still writes the pages back.
            ttl=0 if force else _resolve_cache_ttl(mode, season_id),
        )
    except Exception as e:
        logger.warning(f"分数线趋势刷新失败: {e}")
        return False

    if not players:
        return False
    try:
        _record_cutoff_snapshot(
            mode, season_id, _extract_cutoff_scores(players), force=force
        )
    except Exception as e:
        logger.warning(f"分数线趋势快照记录失败: {e}")
        return False
    return True


def _fmt_score(value) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _signed_delta(delta: float) -> str:
    return f"+{delta:g}" if delta > 0 else f"{delta:g}"


def _fmt_snapshot_ts(ts: str) -> str:
    try:
        return datetime.strptime(str(ts), CUTOFF_TIME_FMT).strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(ts)


def _snapshot_times(history: list[dict]) -> list[datetime]:
    times = []
    for snapshot in history:
        try:
            times.append(datetime.strptime(str(snapshot.get("ts", "")), CUTOFF_TIME_FMT))
        except (TypeError, ValueError):
            continue
    times.sort()
    return times


def _snapshot_span(history: list[dict]) -> float:
    times = _snapshot_times(history)
    if len(times) < 2:
        return 0.0
    return (times[-1] - times[0]).total_seconds()


def _snapshot_median_gap(history: list[dict]) -> float | None:
    times = _snapshot_times(history)
    if len(times) < 2:
        return None
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    return statistics.median(gaps)


def _resample_history(history: list[dict], step_seconds: int) -> list[dict]:
    """Keep the latest snapshot per fixed time bucket.

    The returned timestamp is the bucket midpoint so that all plotted points
    are evenly spaced, even when the last bucket is only partially covered.
    """
    buckets: dict[int, dict] = {}
    for snapshot in history:
        try:
            ts = datetime.strptime(str(snapshot.get("ts", "")), CUTOFF_TIME_FMT)
        except (TypeError, ValueError):
            continue
        buckets[int(ts.timestamp()) // step_seconds] = snapshot
    return [
        {
            **buckets[key],
            "ts": datetime.fromtimestamp((key + 0.5) * step_seconds).strftime(CUTOFF_TIME_FMT),
        }
        for key in sorted(buckets)
    ]


def _select_trend_view(
    history: list[dict], preferred_tier: int | None = None
) -> tuple[list[dict], str, bool]:
    """Pick the 1-hour or 6-hour tier and, if needed, the most recent window.

    Every plotted point gets its score printed, so the view is capped at
    TREND_MAX_LABELED_POINTS to keep neighbouring labels from overlapping.
    """
    if preferred_tier == 3600:
        hourly = _resample_history(history, 3600)
        if len(hourly) <= TREND_MAX_LABELED_POINTS:
            return hourly, "1小时", False
        return hourly[-TREND_MAX_LABELED_POINTS:], "1小时", True

    if preferred_tier == 6 * 3600:
        six_hourly = _resample_history(history, 6 * 3600)
        if len(six_hourly) <= TREND_MAX_LABELED_POINTS:
            return six_hourly, "6小时", False
        return six_hourly[-TREND_MAX_LABELED_POINTS:], "6小时", True

    raw_gap = _snapshot_median_gap(history)
    if raw_gap is not None and raw_gap >= 6 * 3600:
        # The data itself is already at 6-hour (or sparser) resolution;
        # do not pretend that resampling to 1-hour adds detail.
        six_hourly = _resample_history(history, 6 * 3600)
        if len(six_hourly) <= TREND_MAX_LABELED_POINTS:
            return six_hourly, "6小时", False
        return six_hourly[-TREND_MAX_LABELED_POINTS:], "6小时", True

    hourly = _resample_history(history, 3600)
    if len(hourly) <= TREND_MAX_LABELED_POINTS:
        return hourly, "1小时", False
    if _snapshot_span(hourly) <= 86400:
        # Still within a day: keep 1-hour detail and show the latest window.
        return hourly[-TREND_MAX_LABELED_POINTS:], "1小时", True

    six_hourly = _resample_history(history, 6 * 3600)
    if len(six_hourly) <= TREND_MAX_LABELED_POINTS:
        return six_hourly, "6小时", False

    return six_hourly[-TREND_MAX_LABELED_POINTS:], "6小时", True


def _trend_axis_format(view: list[dict]) -> str:
    times = _snapshot_times(view)
    if len(times) >= 2:
        # Time-only labels repeat once the chart crosses midnight.
        return "%m-%d\n%H:%M" if times[0].date() != times[-1].date() else "%H:%M"
    return "%H:%M"


def _format_trend_view(view: list[dict], tier: str, windowed: bool) -> str | None:
    if len(view) < 2:
        return None
    span_hours = _snapshot_span(view) / 3600
    span_text = f"{span_hours:.0f} 小时" if span_hours < 48 else f"{span_hours / 24:.1f} 天"
    window_note = "，仅显示最近一段" if windowed else ""
    return f"图表: {tier}档 · {len(view)} 个点（约 {span_text}{window_note}）"


TREND_TIER_ALIASES = {
    "1h": 3600, "1小时": 3600,
    "6h": 6 * 3600, "6小时": 6 * 3600,
}


def _parse_trend_args(user_input: str) -> tuple[int | None, str | None]:
    """Parse an optional 1h/6h tier; 分数线趋势 only covers the live season."""
    tier = None
    for token in user_input.split():
        key = token.lower()
        if key in TREND_TIER_ALIASES:
            value = TREND_TIER_ALIASES[key]
            if tier is not None and tier != value:
                return None, "档位只能选一个（1h 或 6h）。"
            tier = value
        else:
            return (
                None,
                "分数线趋势只统计当前赛季，不需要指定赛季。\n"
                "用法：分数线趋势 [1h|6h]",
            )
    return tier, None


def _format_cutoff_trend(
    history: list[dict],
    season_name: str,
    view_info: tuple[list[dict], str, bool] | None = None,
) -> str:
    lines = [f"国服地下竞技场{_season_display(season_name)}分数线趋势"]
    lines.append(
        f"快照: {len(history)} 个"
        f"（{_fmt_snapshot_ts(history[0].get('ts', ''))} ~ "
        f"{_fmt_snapshot_ts(history[-1].get('ts', ''))}）"
    )

    if view_info is None:
        view_info = _select_trend_view(history)
    view, tier, windowed = view_info
    view_line = _format_trend_view(view, tier, windowed)
    if view_line:
        lines.append(view_line)

    for rank in CUTOFF_RANKS:
        values = []
        for snapshot in history:
            raw = (snapshot.get("scores") or {}).get(str(rank))
            if raw is not None:
                try:
                    values.append(float(raw))
                except (TypeError, ValueError):
                    pass
        if not values:
            continue

        latest = values[-1]
        earliest = values[0]
        previous = values[-2] if len(values) >= 2 else latest
        lines.append(
            f"前{rank}: {_fmt_score(latest)}"
            f"（较上次 {_signed_delta(latest - previous)}，"
            f"较首次 {_signed_delta(latest - earliest)}）"
        )

    if len(history) < 2:
        lines.append(
            "至少需要 2 个快照才能看出趋势；"
            "每次查询「分数线」会自动记录（1 小时内不重复）。"
        )
    return "\n".join(lines)


def _generate_cutoff_trend_chart(
    view: list[dict], season_name: str, tier: str, windowed: bool = False
) -> Path:
    """Line chart with every point's score printed (no prediction)."""
    xs = [datetime.strptime(str(s.get("ts", "")), CUTOFF_TIME_FMT) for s in view]
    colors = ["#C44E52", "#DD8452", "#55A868", "#4C72B0", "#8172B3"]
    font_prop = font_manager.FontProperties(fname=CHART_FONT_PATH, size=10)
    label_font = font_manager.FontProperties(fname=CHART_FONT_PATH, size=7)
    title_font = font_manager.FontProperties(fname=CHART_FONT_PATH, size=13)
    axis_fmt = _trend_axis_format(view)

    fig, ax = plt.subplots(figsize=(13, 6.5))
    for rank, color in zip(CUTOFF_RANKS, colors):
        points = []
        for x, snapshot in zip(xs, view):
            raw = (snapshot.get("scores") or {}).get(str(rank))
            if raw is None:
                continue
            try:
                points.append((x, float(raw)))
            except (TypeError, ValueError):
                continue
        if not points:
            continue

        ax.plot(
            [p[0] for p in points],
            [p[1] for p in points],
            color=color,
            linewidth=2,
            marker="o",
            markersize=3,
            label=f"前{rank}",
        )
        # Every plotted point carries its value; the view size is capped so
        # these labels do not overlap.
        for x, y in points:
            ax.annotate(
                f"{y:g}",
                (x, y),
                textcoords="offset points",
                xytext=(0, 5),
                ha="center",
                va="bottom",
                color=color,
                fontproperties=label_font,
                annotation_clip=False,
                clip_on=False,
            )

    ax.set_xlabel("时间", fontproperties=font_prop)
    ax.set_ylabel("分数", fontproperties=font_prop)
    span_seconds = _snapshot_span(view)
    if span_seconds <= 2 * 86400:
        ax.xaxis.set_major_locator(
            mdates.HourLocator(interval=max(1, round(span_seconds / 3600 / 6)))
        )
    else:
        ax.xaxis.set_major_locator(
            mdates.DayLocator(interval=max(1, round(span_seconds / 86400 / 6)))
        )
    ax.xaxis.set_major_formatter(mdates.DateFormatter(axis_fmt))
    fig.autofmt_xdate(rotation=0)
    ax.grid(axis="y", alpha=0.3)
    ax.margins(x=0.04, y=0.10)
    ax.legend(
        prop=font_prop,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.20),
        ncol=len(CUTOFF_RANKS),
        frameon=False,
    )
    window_note = f" · 最近{len(view)}点" if windowed else ""
    ax.set_title(
        f"国服地下竞技场{_season_display(season_name)}分数线趋势"
        f"（{tier}档{window_note}）",
        fontproperties=title_font,
        pad=16,
    )
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    fig.savefig(tmp.name, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return Path(tmp.name)


async def _handle_cutoff_trend(matcher, user_input: str):
    preferred_tier, error = _parse_trend_args(user_input)
    if error:
        await matcher.finish(error)
        return

    season_id = _latest_new
    season_name = _latest_new
    refresh_ok = await _refresh_latest_cutoff_snapshot()
    history = _load_cutoff_history().get("undergroundarena", {}).get(season_id, [])

    if not history:
        if refresh_ok:
            message = (
                f"还没有{_season_display(season_name)}的分数线快照。\n"
                f"每次查询「分数线」会自动记录一条（1 小时内不重复），"
                f"积累 2 个以上后即可查看趋势。"
            )
        else:
            message = (
                f"最新分数线数据抓取失败，且还没有{_season_display(season_name)}的本地快照。\n"
                f"请稍后再试。"
            )
        await matcher.finish(message)
        return

    view, tier, windowed = _select_trend_view(history, preferred_tier)
    text = _format_cutoff_trend(history, season_name, (view, tier, windowed))
    if not refresh_ok:
        text += "\n（最新快照抓取失败，仅显示已记录的数据。）"
    if len(history) < 2:
        await matcher.finish(text)
        return

    if len(view) < 2:
        await matcher.finish(text + "\n（快照间隔太近，暂无可绘制的趋势点。）")
        return

    if CHART_FONT_PATH is None:
        await matcher.finish(text + "\n（系统未找到中文字体，未生成趋势图。）")
        return

    try:
        chart_path = await asyncio.to_thread(
            _generate_cutoff_trend_chart, view, season_name, tier, windowed
        )
    except Exception as e:
        logger.error(f"分数线趋势绘图报错: {e}")
        await matcher.finish(text + "\n（趋势图生成失败，已省略。）")
        return

    await matcher.finish(
        MessageSegment.text(text + "\n") + MessageSegment.image(file=chart_path)
    )


@cutoff_cmd.handle()
async def handle_cutoff(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    mode = "undergroundarena"
    mode_display = "地下竞技场"
    season_id = SEASON_ALIASES["默认"]  # latest season
    season_name = "最新赛季"

    # Accept optional season parameter
    if user_input:
        parts = user_input.split()
        if parts and parts[0].isdigit():
            num = int(parts[0])
            if 1 <= num <= int(_latest_new):
                season_id = str(num)
                season_name = str(num)

    try:
        all_players = await _fetch_all_pages(mode, season_id, CUTOFF_PAGES, use_cache=True, ttl=_resolve_cache_ttl(mode, season_id))

        if not all_players:
            await cutoff_cmd.finish(f"未查询到{_season_display(season_name)}的榜单数据。")

        try:
            _record_cutoff_snapshot(mode, season_id, _extract_cutoff_scores(all_players))
        except Exception as e:
            logger.warning(f"分数线快照记录失败: {e}")

        lines = [f"国服{mode_display}{_season_display(season_name)}分数线"]
        for cutoff in CUTOFF_RANKS:
            if cutoff <= len(all_players):
                player = all_players[cutoff - 1]
                name = player.get("battle_tag", "隐藏玩家").split("#")[0]
                score = player.get("score", 0)
                lines.append(f"第{cutoff}名 - {name} - {score}")
            else:
                lines.append(f"[前{cutoff}] 第{cutoff}名 - 数据不足")

        await cutoff_cmd.finish("\n".join(lines))

    except FinishedException:
        raise
    except httpx.TimeoutException:
        await cutoff_cmd.finish("⏳ 请求官方接口超时，请稍后再试。")
    except Exception as e:
        logger.error(f"分数线查询报错: {e}")
        await cutoff_cmd.finish("❌ 查询发生未知错误，请联系管理员。")


@cutoff_trend_cmd.handle()
async def handle_cutoff_trend(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    try:
        await _handle_cutoff_trend(cutoff_trend_cmd, user_input)
    except FinishedException:
        raise
    except Exception as e:
        logger.error(f"分数线趋势查询报错: {e}")
        await cutoff_trend_cmd.finish("❌ 查询分数线趋势发生未知错误，请联系管理员。")


# ============================================================
# Scheduled cutoff snapshots
# ============================================================

async def _hourly_cutoff_snapshot():
    """Hourly job: force a fresh read shortly after the data update."""
    await _refresh_latest_cutoff_snapshot(force=True)


async def _catch_up_cutoff_snapshot():
    await asyncio.sleep(15)
    await _refresh_latest_cutoff_snapshot()


_startup_catch_up_task: asyncio.Task | None = None

if _apscheduler is not None:
    _apscheduler.add_job(
        _hourly_cutoff_snapshot,
        "cron",
        minute=10,
        id="arena_cutoff_hourly",
        timezone=CUTOFF_TZ,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=1800,
        replace_existing=True,
    )

    @get_driver().on_startup
    async def _start_cutoff_catch_up():
        global _startup_catch_up_task
        _startup_catch_up_task = asyncio.create_task(_catch_up_cutoff_snapshot())
