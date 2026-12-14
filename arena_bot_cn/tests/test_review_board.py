import json
import shutil
import tempfile
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from arena_bot_cn.plugins import review_board as rb


# ============================================================
# Fixtures / helpers
# ============================================================

@pytest.fixture
def tmpdata(monkeypatch):
    tmpdir = Path(tempfile.mkdtemp())
    monkeypatch.setattr(rb, "DATA_DIR", tmpdir)
    rb._records_cache = None
    yield tmpdir
    shutil.rmtree(tmpdir, ignore_errors=True)
    rb._records_cache = None


def _seed(path: Path, records: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"records": records}, f, ensure_ascii=False, indent=2)
    rb._records_cache = None


def _rec(student="浅陌", reviewer="浮生若梦", cls="牧师", games=1,
         added_at="2026-12-10 20:15:00", status="pending", **extra):
    rec = {"student": student, "reviewer": reviewer, "class": cls,
           "games": games, "added_at": added_at, "status": status}
    rec.update(extra)
    return rec


# ============================================================
# Data layer
# ============================================================

class TestDataLayer:
    def test_load_empty(self, tmpdata):
        assert rb._load_records() == []

    def test_save_load_roundtrip(self, tmpdata):
        rb._save_records([_rec()])
        loaded = rb._load_records()
        assert loaded == [_rec()]

    def test_load_corrupt_json(self, tmpdata):
        (tmpdata / rb.RECORDS_FILENAME).write_text("{not valid", encoding="utf-8")
        rb._records_cache = None
        assert rb._load_records() == []

    def test_load_bare_list(self, tmpdata):
        (tmpdata / rb.RECORDS_FILENAME).write_text(
            json.dumps([_rec()], ensure_ascii=False), encoding="utf-8")
        rb._records_cache = None
        assert rb._load_records() == [_rec()]

    def test_cache_hit_after_file_removed(self, tmpdata):
        rb._save_records([_rec()])
        (tmpdata / rb.RECORDS_FILENAME).unlink()
        assert rb._load_records() == [_rec()]

    def test_thread_safety(self, tmpdata):
        errors = []

        def load():
            try:
                rb._load_records()
            except Exception as e:  # pragma: no cover
                errors.append(e)

        threads = [threading.Thread(target=load) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []


# ============================================================
# Arg parsing
# ============================================================

class TestParseUpload:
    def test_three_tokens_default_one_game(self):
        rec, err = rb._parse_upload_args("浅陌 浮生若梦 牧师")
        assert err is None
        assert rec == {"student": "浅陌", "reviewer": "浮生若梦", "class": "牧师",
                       "games": 1, "status": "pending"}

    def test_four_tokens_games(self):
        rec, err = rb._parse_upload_args("皮皮 阿强 死骑 3局")
        assert err is None
        assert rec["class"] == "死亡骑士"
        assert rec["games"] == 3

    def test_bare_digit_games(self):
        rec, err = rb._parse_upload_args("皮皮 阿强 死骑 3")
        assert err is None and rec["games"] == 3

    def test_glued_class_and_games(self):
        rec, err = rb._parse_upload_args("皮皮 阿强 死骑3局")
        assert err is None
        assert rec["class"] == "死亡骑士"
        assert rec["games"] == 3

    def test_reviewer_optional(self):
        rec, err = rb._parse_upload_args("浅陌 牧师")
        assert err is None
        assert rec["reviewer"] == ""
        assert rec["class"] == "牧师"
        assert rec["games"] == 1

    def test_reviewer_optional_with_games(self):
        rec, err = rb._parse_upload_args("浅陌 牧师 3局")
        assert err is None
        assert rec["reviewer"] == ""
        assert rec["class"] == "牧师"
        assert rec["games"] == 3

    def test_reviewer_optional_alias_and_bare_digit(self):
        rec, err = rb._parse_upload_args("浅陌 法 3")
        assert err is None
        assert rec["reviewer"] == ""
        assert rec["class"] == "法师"
        assert rec["games"] == 3

    def test_reviewer_optional_glued_class(self):
        rec, err = rb._parse_upload_args("浅陌 死骑3局")
        assert err is None
        assert rec["reviewer"] == ""
        assert rec["class"] == "死亡骑士"
        assert rec["games"] == 3

    def test_reviewer_named_like_class_still_parsed(self):
        # 歧义容忍：第二词是职业但后面不是局数时，仍按「复盘人 职业」解析
        rec, err = rb._parse_upload_args("浅陌 法 牧师")
        assert err is None
        assert rec["reviewer"] == "法"
        assert rec["class"] == "牧师"

    def test_too_few(self):
        _, err = rb._parse_upload_args("浅陌 浮生若梦")
        assert err is not None and "合法职业" in err

    def test_empty(self):
        _, err = rb._parse_upload_args("")
        assert err is not None and "必填" in err

    def test_too_many(self):
        _, err = rb._parse_upload_args("a b 牧师 1 2")
        assert err is not None and "只能登记一条" in err

    def test_bad_class(self):
        _, err = rb._parse_upload_args("浅陌 浮生若梦 骑士王 1")
        assert err is not None and "合法职业" in err

    def test_bad_games(self):
        _, err = rb._parse_upload_args("浅陌 浮生若梦 牧师 多")
        assert err is not None

    def test_zero_games(self):
        _, err = rb._parse_upload_args("浅陌 浮生若梦 牧师 0")
        assert err is not None and "≥ 1" in err

    def test_double_games_rejected(self):
        _, err = rb._parse_upload_args("浅陌 死骑3局 3")
        assert err is not None and "重复" in err


class TestParseComplete:
    def test_empty(self):
        _, _, err = rb._parse_complete_args("")
        assert err is not None

    def test_indices_only(self):
        indices, reviewer, err = rb._parse_complete_args("1 3")
        assert err is None and indices == [1, 3] and reviewer is None

    def test_index_with_reviewer(self):
        indices, reviewer, err = rb._parse_complete_args("1 阿强")
        assert err is None and indices == [1] and reviewer == "阿强"

    def test_batch_with_reviewer(self):
        indices, reviewer, err = rb._parse_complete_args("1 2 阿强")
        assert err is None and indices == [1, 2] and reviewer == "阿强"

    def test_reviewer_without_index(self):
        _, _, err = rb._parse_complete_args("阿强")
        assert err is not None

    def test_zero(self):
        _, _, err = rb._parse_complete_args("0")
        assert err is not None

    def test_reviewer_with_spaces_rejected(self):
        _, _, err = rb._parse_complete_args("1 阿 强")
        assert err is not None and "一个词" in err


class TestParseIndices:
    def test_empty(self):
        _, err = rb._parse_indices("", "完成复盘")
        assert err is not None and "完成复盘" in err

    def test_valid(self):
        idx, err = rb._parse_indices("1 3", "完成复盘")
        assert err is None and idx == [1, 3]

    def test_non_digit(self):
        _, err = rb._parse_indices("1 a", "完成复盘")
        assert err is not None

    def test_zero(self):
        _, err = rb._parse_indices("0", "完成复盘")
        assert err is not None


# ============================================================
# Handlers
# ============================================================

class TestHandlers:
    def setup_method(self):
        self.matcher = AsyncMock()

    def _reply(self):
        return self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_upload_then_list(self, tmpdata):
        await rb._handle_upload(self.matcher, "浅陌 浮生若梦 牧师 1局")
        assert "已登记" in self._reply()
        assert "1 条" in self._reply()

        await rb._handle_upload(self.matcher, "皮皮 阿强 死骑 3局")
        assert "2 条" in self._reply()

        await rb._handle_list(self.matcher)
        reply = self._reply()
        assert "待复盘录像" in reply
        assert "共 2 条" in reply
        assert "序号" in reply and "学员" in reply and "复盘人" in reply
        assert "浅陌" in reply and "牧师" in reply and "浮生若梦" in reply
        assert "皮皮" in reply and "死亡骑士" in reply and "阿强" in reply

    @pytest.mark.asyncio
    async def test_list_empty(self, tmpdata):
        await rb._handle_list(self.matcher)
        assert "没有" in self._reply()

    @pytest.mark.asyncio
    async def test_complete_marks_done_and_renumbers(self, tmpdata):
        rb._save_records([_rec(student="A"), _rec(student="B"), _rec(student="C")])
        await rb._handle_complete(self.matcher, "1")
        assert "✅ 已完成复盘 1 条" in self._reply()
        assert "当前待复盘 2 条" in self._reply()

        records = rb._load_records()
        assert [r["student"] for r in records] == ["A", "B", "C"]
        assert records[0]["status"] == "done"
        assert records[0].get("completed_at")
        assert records[1]["status"] == "pending"

        await rb._handle_list(self.matcher)
        reply = self._reply()
        assert "B" in reply and "C" in reply and "A" not in reply

        await rb._handle_list(self.matcher, show_history=True)
        reply = self._reply()
        assert "已完成复盘" in reply and "A" in reply
        assert "完成时间" in reply

    @pytest.mark.asyncio
    async def test_complete_fills_reviewer(self, tmpdata):
        rb._save_records([_rec(student="A", reviewer="")])
        await rb._handle_complete(self.matcher, "1 阿强")
        assert "阿强" in self._reply()
        record = rb._load_records()[0]
        assert record["status"] == "done"
        assert record["reviewer"] == "阿强"

    @pytest.mark.asyncio
    async def test_complete_without_reviewer_keeps_blank(self, tmpdata):
        rb._save_records([_rec(student="A", reviewer="")])
        await rb._handle_complete(self.matcher, "1")
        assert rb._load_records()[0]["reviewer"] == ""
        await rb._handle_list(self.matcher, show_history=True)
        assert "待定" in self._reply()

    @pytest.mark.asyncio
    async def test_delete_removes(self, tmpdata):
        rb._save_records([_rec(student="A"), _rec(student="B")])
        await rb._handle_delete(self.matcher, "2")
        assert "已删除" in self._reply()
        assert [r["student"] for r in rb._load_records()] == ["A"]

    @pytest.mark.asyncio
    async def test_delete_does_not_touch_history(self, tmpdata):
        rb._save_records([
            _rec(student="A", status="done", completed_at="2026-12-10 21:00:00"),
            _rec(student="B"),
        ])
        await rb._handle_delete(self.matcher, "1")
        assert [r["student"] for r in rb._load_records()] == ["A"]

    @pytest.mark.asyncio
    async def test_batch_complete(self, tmpdata):
        rb._save_records([_rec(student="A"), _rec(student="B"), _rec(student="C")])
        await rb._handle_complete(self.matcher, "1 3")
        records = rb._load_records()
        assert [r["status"] for r in records] == ["done", "pending", "done"]

    @pytest.mark.asyncio
    async def test_invalid_index_aborts_all(self, tmpdata):
        rb._save_records([_rec(student="A"), _rec(student="B")])
        await rb._handle_complete(self.matcher, "1 9")
        assert "不存在" in self._reply()
        assert [r["status"] for r in rb._load_records()] == ["pending", "pending"]

    @pytest.mark.asyncio
    async def test_remove_on_empty(self, tmpdata):
        await rb._handle_complete(self.matcher, "1")
        assert "没有" in self._reply()

    @pytest.mark.asyncio
    async def test_duplicate_index_completed_once(self, tmpdata):
        rb._save_records([_rec(student="A"), _rec(student="B")])
        await rb._handle_complete(self.matcher, "1 1")
        assert "1 条" in self._reply()
        records = rb._load_records()
        assert [r["status"] for r in records] == ["done", "pending"]

    @pytest.mark.asyncio
    async def test_upload_count_ignores_history(self, tmpdata):
        rb._save_records([_rec(student="A", status="done",
                               completed_at="2026-12-10 21:00:00")])
        await rb._handle_upload(self.matcher, "浅陌 牧师")
        assert "当前待复盘 1 条" in self._reply()

    @pytest.mark.asyncio
    async def test_list_empty_with_history_hint(self, tmpdata):
        rb._save_records([_rec(student="A", status="done",
                               completed_at="2026-12-10 21:00:00")])
        await rb._handle_list(self.matcher)
        reply = self._reply()
        assert "没有待复盘" in reply and "历史" in reply
        assert "A" not in reply


class TestRender:
    def test_disp_width(self):
        assert rb._disp_width("ab") == 2
        assert rb._disp_width("浅陌") == 4
        assert rb._disp_width("A浅") == 3

    def test_pad(self):
        assert rb._pad("浅陌", 6) == "浅陌  "
        assert rb._pad("abc", 2) == "abc"

    def test_columns_aligned(self):
        numbered = [
            (1, _rec(student="浅陌", cls="牧师", reviewer="浮生若梦")),
            (2, _rec(student="阿里山大王", cls="死亡骑士", reviewer="小明")),
        ]
        lines = rb._render_records(numbered).splitlines()
        assert lines[0].startswith("序号")

        def col_start(line, token):
            return rb._disp_width(line[: line.index(token)])

        # 职业列、复盘人列在每一行的显示起始位置一致
        assert col_start(lines[1], "牧师") == col_start(lines[2], "死亡骑士")
        assert col_start(lines[1], "浮生若梦") == col_start(lines[2], "小明")
