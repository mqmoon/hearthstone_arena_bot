"""复盘录像公告板。

群里的"待复盘录像"台账：登记一条录像 → 看清单 → 复盘完移除。
板子只存待复盘的记录，按登记顺序（即添加时间升序）排列，编号 1..N 连续。

命令：
  上传复盘 学员 复盘人 职业 [N局]   —— 登记一条待复盘
  复盘清单                          —— 查看看板
  完成复盘 序号 [序号...]           —— 复盘完，移除
  删除复盘 序号 [序号...]           —— 登记错了，移除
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
    "用法：上传复盘 学员 复盘人 职业 [N局]\n"
    "示例：上传复盘 浅陌 浮生若梦 牧师 1局\n"
    "示例：上传复盘 皮皮 阿强 死骑 3局"
)


def _parse_upload_args(user_input: str) -> tuple[dict | None, str | None]:
    """Parse upload args. Returns (record, error). One record per command."""
    parts = user_input.split()
    if len(parts) < 3:
        return None, "参数不足，学员、复盘人、职业均为必填。\n" + UPLOAD_USAGE
    if len(parts) > 4:
        return None, "参数过多，每条命令只能登记一条记录。\n" + UPLOAD_USAGE

    student, reviewer = parts[0], parts[1]
    games = 1

    if len(parts) == 3:
        class_str = parts[2]
        # 容忍"死骑3局"这类连写，兼容用户习惯
        if _resolve_class(class_str) is None:
            m = re.fullmatch(r"(.+?)(\d+)(?:局)?", class_str)
            if m is not None and _resolve_class(m.group(1)) is not None:
                class_str = m.group(1)
                games = int(m.group(2))
    else:  # len(parts) == 4
        class_str = parts[2]
        token = parts[3]
        num = token[:-1] if token.endswith("局") else token
        if not num.isdigit():
            return None, f"局数「{token}」不是有效数字（应形如 3 或 3局）。\n" + UPLOAD_USAGE
        games = int(num)

    class_name = _resolve_class(class_str)
    if class_name is None:
        return None, (
            f"「{class_str}」不是合法的职业名称或别名。\n"
            f"合法职业：{' / '.join(CLASS_NAMES)}"
        )
    if games < 1:
        return None, f"局数必须 ≥ 1，实际为 {games}。"

    return {
        "student": student,
        "reviewer": reviewer,
        "class": class_name,
        "games": games,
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


def _render_records(numbered: list[tuple[int, dict]]) -> str:
    """Render records as a column-aligned table.

    `numbered` is a list of (序号, record) pairs so that both the live board
    (1..N) and a removal echo (original numbers) can reuse the same renderer.
    """
    headers = ["序号", "学员", "职业", "局数", "复盘人", "添加时间"]
    rows = [
        [
            str(number),
            str(r.get("student", "?")),
            str(r.get("class", "?")),
            str(r.get("games", 1)),
            str(r.get("reviewer", "?")),
            _format_time(r.get("added_at", "")),
        ]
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

    await matcher.finish(f"✅ 已登记（当前待复盘 {len(records)} 条）")


async def _handle_list(matcher):
    records = _load_records()
    if not records:
        await matcher.finish("当前没有待复盘的录像。")
        return

    table = _render_records(list(enumerate(records, start=1)))
    await matcher.finish(f"【待复盘录像】共 {len(records)} 条\n{table}")


async def _handle_remove(matcher, user_input: str, action_word: str, header: str):
    indices, error = _parse_indices(user_input, action_word)
    if error:
        await matcher.finish(error)
        return

    records = _load_records()
    total = len(records)
    if total == 0:
        await matcher.finish("当前没有待复盘的录像。")
        return

    invalid = sorted({idx for idx in indices if idx > total})
    if invalid:
        await matcher.finish(
            f"序号 {invalid} 不存在（当前共 {total} 条），本次未做任何操作。"
        )
        return

    unique_sorted = sorted(set(indices))
    removed = [(idx, records[idx - 1]) for idx in unique_sorted]
    for idx in reversed(unique_sorted):
        del records[idx - 1]
    _save_records(records)

    lines = [f"{header} {len(unique_sorted)} 条：", _render_records(removed)]
    lines.append(f"当前待复盘 {len(records)} 条")
    await matcher.finish("\n".join(lines))


async def _handle_complete(matcher, user_input: str):
    await _handle_remove(matcher, user_input, "完成复盘", "✅ 已完成复盘并移除")


async def _handle_delete(matcher, user_input: str):
    await _handle_remove(matcher, user_input, "删除复盘", "🗑️ 已删除")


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
async def handle_list(event: MessageEvent):
    try:
        await _handle_list(list_cmd)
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
