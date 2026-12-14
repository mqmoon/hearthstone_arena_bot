"""复盘录像公告板。

群里的"待复盘录像"台账：登记一条录像 → 看清单 → 复盘完标记已完成。
复盘人可以先留空，完成复盘时再补填。已完成的记录保留为历史，不再删除。

命令：
  上传复盘 学员 [复盘人] 职业 [N局]       —— 登记一条待复盘（复盘人可留空）
  复盘清单 [历史]                         —— 查看待复盘列表；历史=已完成的记录
  完成复盘 序号 [序号...] [复盘人]        —— 复盘完，标记已完成并可补填复盘人
  删除复盘 序号 [序号...]                 —— 登记错了，移除
"""

import json
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Message, MessageEvent
from nonebot.params import CommandArg
from nonebot.log import logger
from nonebot.exception import FinishedException

DATA_DIR = Path(__file__).parent.parent.parent / "data" / "arena_bot_cn"
DATA_DIR.mkdir(parents=True, exist_ok=True)

RECORDS_FILENAME = "review_records.json"
TIME_STORE_FMT = "%Y-%m-%d %H:%M:%S"
TIME_DISPLAY_FMT = "%m-%d %H:%M"

_records_cache: list | None = None
_records_cache_lock = threading.Lock()

# 与 battle_record.py 中的职业表保持一致（改动时两处同步）。
CLASS_NAMES = [
    "恶魔猎手", "德鲁伊", "猎人", "法师",
    "圣骑士", "牧师", "潜行者", "萨满祭司",
    "术士", "死亡骑士", "战士",
]

CLASS_ALIASES: dict[str, str] = {
    "dk": "死亡骑士",
    "死骑": "死亡骑士",
    "dh": "恶魔猎手",
    "瞎子": "恶魔猎手",
    "瞎": "恶魔猎手",
    "sm": "萨满祭司",
    "萨满": "萨满祭司",
    "萨": "萨满祭司",
    "fs": "法师",
    "法": "法师",
    "lr": "猎人",
    "猎": "猎人",
    "sq": "圣骑士",
    "骑": "圣骑士",
    "圣骑": "圣骑士",
    "骑士": "圣骑士",
    "ms": "牧师",
    "牧": "牧师",
    "dz": "潜行者",
    "贼": "潜行者",
    "盗贼": "潜行者",
    "ss": "术士",
    "术": "术士",
    "zs": "战士",
    "战": "战士",
    "dly": "德鲁伊",
    "德": "德鲁伊",
    "小德": "德鲁伊",
}


def _resolve_class(name: str) -> str | None:
    """Resolve a class name or alias (case-insensitive) to canonical class name."""
    name_lower = name.lower()
    if name_lower in CLASS_ALIASES:
        return CLASS_ALIASES[name_lower]
    for cls_name in CLASS_NAMES:
        if name_lower == cls_name.lower():
            return cls_name
    return None


# ============================================================
# Data layer
# ============================================================

def _load_records() -> list[dict]:
    global _records_cache
    with _records_cache_lock:
        if _records_cache is not None:
            return _records_cache

    path = DATA_DIR / RECORDS_FILENAME
    records: list[dict] = []
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                loaded = raw.get("records", [])
                records = loaded if isinstance(loaded, list) else []
            elif isinstance(raw, list):
                records = raw
        except Exception:
            records = []

    with _records_cache_lock:
        if _records_cache is None:
            _records_cache = records
        return _records_cache


def _save_records(records: list[dict]) -> None:
    global _records_cache
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / RECORDS_FILENAME, "w", encoding="utf-8") as f:
        json.dump({"records": records}, f, ensure_ascii=False, indent=2)
    with _records_cache_lock:
        _records_cache = records


# ============================================================
# Parsing helpers
# ============================================================

UPLOAD_USAGE = (
    "用法：上传复盘 学员 [复盘人] 职业 [N局]\n"
    "复盘人可留空，复盘结束后用「完成复盘 序号 复盘人」补填。\n"
    "示例：上传复盘 浅陌 牧师 1局\n"
    "示例：上传复盘 浅陌 浮生若梦 牧师 1局\n"
    "示例：上传复盘 皮皮 阿强 死骑 3局"
)


def _split_class_games(token: str) -> tuple[str | None, int | None]:
    """Split a token into (class_str, games) if it looks like a class or a
    glued class+games token (e.g. 死骑3局). Returns (None, None) otherwise."""
    canonical = _resolve_class(token)
    if canonical is not None:
        return canonical, None
    m = re.fullmatch(r"(.+?)(\d+)(?:局)?", token)
    if m is not None:
        canonical = _resolve_class(m.group(1))
        if canonical is not None:
            return canonical, int(m.group(2))
    return None, None


def _is_games_token(token: str) -> bool:
    num = token[:-1] if token.endswith("局") else token
    return num.isdigit()


def _parse_upload_args(user_input: str) -> tuple[dict | None, str | None]:
    """Parse upload args. Returns (record, error). One record per command.

    The reviewer is optional: 「学员 职业」「学员 职业 N局」「学员 复盘人 职业」
    are all accepted. When the second token is a resolvable class name it is
    treated as the class (reviewer left blank); otherwise it is the reviewer.
    """
    parts = user_input.split()
    if len(parts) < 2:
        return None, "参数不足，学员和职业为必填（复盘人可留空）。\n" + UPLOAD_USAGE
    if len(parts) > 4:
        return None, "参数过多，每条命令只能登记一条记录。\n" + UPLOAD_USAGE

    student = parts[0]
    rest = parts[1:]
    reviewer = ""
    games_token: str | None = None

    if len(rest) == 1:
        class_token = rest[0]
    elif len(rest) == 2:
        cls, glued = _split_class_games(rest[0])
        # 「学员 职业 N局」 when the first token is a class and the second a
        # game count; otherwise 「学员 复盘人 职业」.
        if cls is not None and (glued is not None or _is_games_token(rest[1])):
            class_token, games_token = rest[0], rest[1]
        else:
            reviewer, class_token = rest[0], rest[1]
    else:  # len(rest) == 3: 学员 复盘人 职业 N局
        reviewer, class_token, games_token = rest[0], rest[1], rest[2]

    class_str, glued_games = _split_class_games(class_token)
    if class_str is None:
        return None, (
            f"「{class_token}」不是合法的职业名称或别名。\n"
            f"合法职业：{' / '.join(CLASS_NAMES)}"
        )

    if games_token is not None:
        if glued_games is not None:
            return None, "局数重复指定，请不要同时使用「职业N局」和单独的局数。\n" + UPLOAD_USAGE
        if not _is_games_token(games_token):
            return None, f"局数「{games_token}」不是有效数字（应形如 3 或 3局）。\n" + UPLOAD_USAGE
        num = games_token[:-1] if games_token.endswith("局") else games_token
        games = int(num)
    elif glued_games is not None:
        games = glued_games
    else:
        games = 1

    if games < 1:
        return None, f"局数必须 ≥ 1，实际为 {games}。"

    return {
        "student": student,
        "reviewer": reviewer,
        "class": class_str,
        "games": games,
        "status": "pending",
    }, None


def _parse_indices(user_input: str, action_word: str) -> tuple[list[int] | None, str | None]:
    """Parse 1-based indices. Returns (indices, error)."""
    parts = user_input.split()
    if not parts:
        return None, (
            f"请指定要{action_word}的序号。\n"
            f"示例：{action_word} 1\n"
            f"示例：{action_word} 1 3"
        )
    indices: list[int] = []
    for s in parts:
        if not s.isdigit():
            return None, f"序号「{s}」不是有效数字。"
        idx = int(s)
        if idx < 1:
            return None, f"序号「{idx}」无效，序号从 1 开始。"
        indices.append(idx)
    return indices, None


COMPLETE_USAGE = (
    "用法：完成复盘 序号 [序号...] [复盘人]\n"
    "示例：完成复盘 1\n"
    "示例：完成复盘 1 3 阿强"
)


def _parse_complete_args(user_input: str) -> tuple[list[int] | None, str | None, str | None]:
    """Parse complete args. Returns (indices, reviewer, error).

    Leading numeric tokens are 1-based board indices; an optional trailing
    non-numeric token is the reviewer to fill in at completion time."""
    parts = user_input.split()
    if not parts:
        return None, None, "请指定要完成的序号。\n" + COMPLETE_USAGE

    indices: list[int] = []
    i = 0
    while i < len(parts) and parts[i].isdigit():
        idx = int(parts[i])
        if idx < 1:
            return None, None, f"序号「{idx}」无效，序号从 1 开始。"
        indices.append(idx)
        i += 1

    if not indices:
        return None, None, "请指定要完成的序号（复盘人放在序号之后）。\n" + COMPLETE_USAGE

    rest = parts[i:]
    if len(rest) > 1:
        return None, None, "复盘人只能填一个词（不能包含空格）。\n" + COMPLETE_USAGE

    return indices, (rest[0] if rest else None), None


def _format_time(iso: str) -> str:
    try:
        return datetime.strptime(iso, TIME_STORE_FMT).strftime(TIME_DISPLAY_FMT)
    except Exception:
        return iso or "-"


def _disp_width(text: str) -> int:
    """Monospace display width: CJK/full-width chars count as 2, others as 1."""
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        for ch in text
    )


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _disp_width(text))


def _is_pending(record: dict) -> bool:
    """Records saved before status existed are treated as pending."""
    return record.get("status", "pending") != "done"


def _pending_records(records: list[dict]) -> list[dict]:
    return [r for r in records if _is_pending(r)]


def _done_records(records: list[dict]) -> list[dict]:
    return [r for r in records if not _is_pending(r)]


def _render_records(numbered: list[tuple[int, dict]], with_completed: bool = False) -> str:
    """Render records as a column-aligned table.

    `numbered` is a list of (序号, record) pairs so that both the live board
    (1..N) and a removal echo (original numbers) can reuse the same renderer.
    """
    headers = ["序号", "学员", "职业", "局数", "复盘人", "添加时间"]
    if with_completed:
        headers.append("完成时间")
    rows = [
        [
            str(number),
            str(r.get("student", "?")),
            str(r.get("class", "?")),
            str(r.get("games", 1)),
            str(r.get("reviewer") or "待定"),
            _format_time(r.get("added_at", "")),
        ]
        + ([_format_time(r.get("completed_at", ""))] if with_completed else [])
        for number, r in numbered
    ]

    widths = [_disp_width(h) for h in headers]
    for row in rows:
        for col, cell in enumerate(row):
            widths[col] = max(widths[col], _disp_width(cell))

    def fmt_row(cells: list[str]) -> str:
        return "  ".join(_pad(cell, widths[col]) for col, cell in enumerate(cells)).rstrip()

    lines = [fmt_row(headers)]
    lines.extend(fmt_row(row) for row in rows)
    return "\n".join(lines)


# ============================================================
# Command handlers
# ============================================================

async def _handle_upload(matcher, user_input: str):
    record, error = _parse_upload_args(user_input)
    if error:
        await matcher.finish(error)
        return

    records = _load_records()
    record["added_at"] = datetime.now().strftime(TIME_STORE_FMT)
    records.append(record)
    _save_records(records)

    await matcher.finish(f"✅ 已登记（当前待复盘 {len(_pending_records(records))} 条）")


async def _handle_list(matcher, show_history: bool = False):
    records = _load_records()

    if show_history:
        done = _done_records(records)
        if not done:
            await matcher.finish("当前没有已完成的复盘记录。")
            return
        table = _render_records(list(enumerate(done, start=1)), with_completed=True)
        await matcher.finish(f"【已完成复盘】共 {len(done)} 条\n{table}")
        return

    pending = _pending_records(records)
    if not pending:
        done_count = len(_done_records(records))
        if done_count:
            await matcher.finish(
                f"当前没有待复盘的录像。\n"
                f"已归档 {done_count} 条已完成记录，可用「复盘清单 历史」查看。"
            )
        else:
            await matcher.finish("当前没有待复盘的录像。")
        return

    table = _render_records(list(enumerate(pending, start=1)))
    await matcher.finish(f"【待复盘录像】共 {len(pending)} 条\n{table}")


async def _handle_complete(matcher, user_input: str):
    indices, reviewer, error = _parse_complete_args(user_input)
    if error:
        await matcher.finish(error)
        return

    records = _load_records()
    pending = _pending_records(records)
    total = len(pending)
    if total == 0:
        await matcher.finish("当前没有待复盘的录像。")
        return

    invalid = sorted({idx for idx in indices if idx > total})
    if invalid:
        await matcher.finish(
            f"序号 {invalid} 不存在（当前共 {total} 条待复盘），本次未做任何操作。"
        )
        return

    unique_sorted = sorted(set(indices))
    completed = [(idx, pending[idx - 1]) for idx in unique_sorted]
    now = datetime.now().strftime(TIME_STORE_FMT)
    for _, record in completed:
        record["status"] = "done"
        record["completed_at"] = now
        if reviewer is not None:
            record["reviewer"] = reviewer
    _save_records(records)

    lines = [f"✅ 已完成复盘 {len(unique_sorted)} 条：", _render_records(completed)]
    lines.append(f"当前待复盘 {len(_pending_records(records))} 条")
    await matcher.finish("\n".join(lines))


async def _handle_delete(matcher, user_input: str):
    indices, error = _parse_indices(user_input, "删除复盘")
    if error:
        await matcher.finish(error)
        return

    records = _load_records()
    pending = _pending_records(records)
    total = len(pending)
    if total == 0:
        await matcher.finish("当前没有待复盘的录像。")
        return

    invalid = sorted({idx for idx in indices if idx > total})
    if invalid:
        await matcher.finish(
            f"序号 {invalid} 不存在（当前共 {total} 条待复盘），本次未做任何操作。"
        )
        return

    unique_sorted = sorted(set(indices))
    removed = [(idx, pending[idx - 1]) for idx in unique_sorted]
    removed_ids = {id(record) for _, record in removed}
    records[:] = [r for r in records if id(r) not in removed_ids]
    _save_records(records)

    lines = [f"🗑️ 已删除 {len(unique_sorted)} 条：", _render_records(removed)]
    lines.append(f"当前待复盘 {len(_pending_records(records))} 条")
    await matcher.finish("\n".join(lines))


# ============================================================
# Command registration
# ============================================================

upload_cmd = on_command("上传复盘", priority=10, block=True)
list_cmd = on_command("复盘清单", priority=10, block=True)
complete_cmd = on_command("完成复盘", priority=10, block=True)
delete_cmd = on_command("删除复盘", priority=10, block=True)


@upload_cmd.handle()
async def handle_upload(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    try:
        await _handle_upload(upload_cmd, user_input)
    except FinishedException:
        raise
    except Exception as e:
        logger.error(f"上传复盘操作报错: {e}")
        await upload_cmd.finish("上传复盘发生未知错误，请联系管理员。")


@list_cmd.handle()
async def handle_list(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    if not user_input:
        show_history = False
    elif user_input.lower() in {"历史", "已完成", "history", "done"}:
        show_history = True
    else:
        await list_cmd.finish(
            "用法：复盘清单 [历史]\n"
            "  复盘清单       → 查看待复盘录像\n"
            "  复盘清单 历史  → 查看已完成的复盘记录"
        )
        return
    try:
        await _handle_list(list_cmd, show_history=show_history)
    except FinishedException:
        raise
    except Exception as e:
        logger.error(f"复盘清单操作报错: {e}")
        await list_cmd.finish("查看复盘清单发生未知错误，请联系管理员。")


@complete_cmd.handle()
async def handle_complete(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    try:
        await _handle_complete(complete_cmd, user_input)
    except FinishedException:
        raise
    except Exception as e:
        logger.error(f"完成复盘操作报错: {e}")
        await complete_cmd.finish("完成复盘发生未知错误，请联系管理员。")


@delete_cmd.handle()
async def handle_delete(event: MessageEvent, args: Message = CommandArg()):
    user_input = args.extract_plain_text().strip()
    try:
        await _handle_delete(delete_cmd, user_input)
    except FinishedException:
        raise
    except Exception as e:
        logger.error(f"删除复盘操作报错: {e}")
        await delete_cmd.finish("删除复盘发生未知错误，请联系管理员。")
