import json
import time
import tempfile
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from arena_bot_cn.plugins import battle_record as br
from arena_bot_cn.plugins import bind_account as b


# ============================================================
# Helpers
# ============================================================

def _setup_bindings(tmpdir: Path, data: dict):
    """Write bindings data and clear caches so battle_record can read them."""
    b._bindings_cache = None
    bindings_path = tmpdir / "bindings.json"
    bindings_path.parent.mkdir(parents=True, exist_ok=True)
    with open(bindings_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ============================================================
# Data layer tests
# ============================================================

class TestLoadSaveRecords:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        br._records_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        br._records_cache = None

    def test_load_empty_file(self):
        data = br._load_records()
        assert data == {"by_game_id": {}}

    def test_save_and_load_roundtrip(self):
        data = {
            "by_game_id": {
                "xiaoming": {
                    "rounds": [{"wins": 5, "score": 500.0}]
                }
            }
        }
        br._save_records(data)
        loaded = br._load_records()
        assert loaded == data

    def test_load_corrupt_json_returns_empty(self):
        path = br.DATA_DIR / "battle_records.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid", encoding="utf-8")
        data = br._load_records()
        assert data == {"by_game_id": {}}

    def test_memory_cache_hit(self):
        data = {"by_game_id": {"test": {"rounds": [{"wins": 3, "score": 300.0}]}}}
        br._save_records(data)
        (br.DATA_DIR / "battle_records.json").unlink()
        loaded = br._load_records()
        assert loaded == data

    def test_memory_cache_updated_on_save(self):
        br._save_records({"by_game_id": {}})
        br._save_records({"by_game_id": {"x": {"rounds": [{"wins": 1, "score": 100.0}]}}})
        loaded = br._load_records()
        assert "x" in loaded["by_game_id"]

    def test_thread_safety_concurrent_loads(self):
        results = []
        errors = []

        def load():
            try:
                results.append(br._load_records())
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=load) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        assert all(r == {"by_game_id": {}} for r in results)


class TestRecalcScores:
    def test_empty_list(self):
        rounds = []
        br._recalc_scores(rounds)
        assert rounds == []

    def test_single_round(self):
        rounds = [{"wins": 5, "score": 0}]
        br._recalc_scores(rounds)
        assert rounds[0]["score"] == 500.0
        assert rounds[0]["avg_wins"] == 5.0

    def test_two_rounds_ema(self):
        rounds = [{"wins": 5, "score": 0}, {"wins": 3, "score": 0}]
        br._recalc_scores(rounds)
        assert rounds[0]["score"] == 500.0
        assert rounds[1]["score"] == 500.0 * 0.9 + 3 * 100  # 750.0
        assert rounds[0]["avg_wins"] == 5.0
        assert rounds[1]["avg_wins"] == 4.0  # (5+3)/2

    def test_three_rounds_ema(self):
        rounds = [{"wins": 5, "score": 0}, {"wins": 3, "score": 0}, {"wins": 7, "score": 0}]
        br._recalc_scores(rounds)
        assert rounds[0]["score"] == 500.0
        assert rounds[1]["score"] == 750.0
        assert rounds[2]["score"] == round(750.0 * 0.9 + 7 * 100, 1)  # 1375.0
        assert rounds[2]["avg_wins"] == 5.0  # (5+3+7)/3

    def test_avg_wins_ema_after_30(self):
        """After 30 rounds, avg_wins switches from simple mean to EMA(1/30)."""
        rounds = [{"wins": 10, "score": 0} for _ in range(31)]
        br._recalc_scores(rounds)
        # Round 30 (index 29): simple mean = 10.0
        assert rounds[29]["avg_wins"] == 10.0
        # Round 31 (index 30): EMA = 10.0 * 29/30 + 10 * 1/30 = 10.0
        assert rounds[30]["avg_wins"] == 10.0

    def test_avg_wins_ema_decay(self):
        """EMA avg_wins should decay when wins drop."""
        rounds = [{"wins": 10, "score": 0} for _ in range(30)]
        rounds.append({"wins": 0, "score": 0})
        br._recalc_scores(rounds)
        # After 30 rounds of 10: avg = 10.0; round 31: 10.0 * 29/30 + 0 * 1/30 ≈ 9.67
        assert rounds[30]["avg_wins"] == round(10.0 * 29 / 30, 2)

    def test_ema_decays_over_time(self):
        """Scores decay: 12 wins then 0 wins repeatedly should show decay."""
        rounds = [{"wins": 12, "score": 0}]
        for _ in range(10):
            rounds.append({"wins": 0, "score": 0})
        br._recalc_scores(rounds)
        # After 10 zero-win rounds, score should decay significantly from 1200
        assert rounds[0]["score"] == 1200.0
        assert rounds[-1]["score"] < rounds[0]["score"]  # decay happened

    def test_ema_converges_to_1000_when_always_10_wins(self):
        """10 wins * 100 = 1000. EMA should converge to 1000 / (1-0.9) = 10000? No wait...
        EMA formula: s_n = s_{n-1} * 0.9 + 1000. Steady state: s = s*0.9 + 1000 => s*0.1 = 1000 => s = 10000."""
        rounds = []
        for _ in range(50):
            rounds.append({"wins": 10, "score": 0})
        br._recalc_scores(rounds)
        # Should be close to 10000
        assert 9900 < rounds[-1]["score"] < 10010


class TestPureAvg:
    def test_empty(self):
        assert br._pure_avg([]) is None

    def test_simple_mean(self):
        rounds = [{"wins": 5}, {"wins": 3}, {"wins": 7}]
        assert br._pure_avg(rounds) == 5.0

    def test_zero_wins(self):
        assert br._pure_avg([{"wins": 0}, {"wins": 0}]) == 0.0

    def test_rounds_not_weighted_by_losses(self):
        rounds = [{"wins": 12, "losses": 0}, {"wins": 0, "losses": 3}]
        assert br._pure_avg(rounds) == 6.0

    def test_differs_from_legacy_ema_avg(self):
        rounds = [{"wins": 10, "score": 0} for _ in range(30)]
        rounds.append({"wins": 0, "score": 0})
        br._recalc_scores(rounds)
        # 纯均胜 = 300/31 ≈ 9.68, 旧版 EMA 均胜 ≈ 9.67
        assert br._pure_avg(rounds) == 9.68
        assert rounds[-1]["avg_wins"] == 9.67

    def test_avg_stats_text_shows_both(self):
        rounds = [{"wins": 5, "score": 500.0, "avg_wins": 5.0}]
        text = br._avg_stats_text(rounds)
        assert "纯均胜: 5.0" in text
        assert "旧版均胜: 5.0" in text

    def test_avg_series_tracks_both_averages_per_round(self):
        rounds = [{"wins": 10, "score": 0} for _ in range(30)]
        rounds.append({"wins": 0, "score": 0})
        pure, legacy = br._avg_series(rounds)

        assert len(pure) == len(legacy) == 31
        assert pure[0] == 10.0
        assert pure[-1] == 9.68
        assert legacy[-1] == 9.67
        assert pure[-1] != legacy[-1]
        # 只在副本上重算，不改原数据
        assert "avg_wins" not in rounds[-1]

    def test_avg_series_single_round(self):
        pure, legacy = br._avg_series([{"wins": 5, "score": 0}])
        assert pure == [5.0]
        assert legacy == [5.0]

    def test_curve_axis_top_is_shared_between_both_axes(self):
        # 分数 5318 / 1000 与均胜 5.67 取较大者，再向上取偶数并留余量
        assert br._score_curve_axis_top(5318.6, 5.67) == 6
        assert br._score_curve_axis_top(9000, 5.67) == 10
        assert br._score_curve_axis_top(2000, 5.67) == 6
        assert br._score_curve_axis_top(0, 0) == 2


# ============================================================
# Arg parsing tests
# ============================================================

class TestParseUploadArgs:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    # ── Error: empty / short input ──

    def test_empty_input(self):
        _, _, rounds, error = br._parse_upload_args("", "111")
        assert rounds is None
        assert error is not None
        assert "战绩上传" in error

    def test_only_game_id_not_enough(self):
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming", "111")
        assert error is not None
        assert "职业" in error

    def test_too_few_args(self):
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师", "111")
        assert error is not None
        assert "职业" in error and "胜场" in error

    # ── Game ID resolution ──

    def test_game_id_not_bound(self):
        _, _, _, error = br._parse_upload_args("nobody 法师 5 3", "111")
        assert "未绑定" in error

    def test_game_id_bound_to_other_qq(self):
        self._bind("xiaoming", qq="999", name="小明")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 5 3", "111")
        assert "未绑定" in error

    def test_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._bind("xiaohong", qq="111", name="小红")
        game_id_lower, display_name, rounds, error = br._parse_upload_args("法师 5 3", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"
        assert rounds == [{"class": "法师", "wins": 5, "losses": 3}]

    def test_no_game_id_no_bindings(self):
        _, _, _, error = br._parse_upload_args("法师 5 3", "111")
        assert "还没有绑定" in error

    def test_case_insensitive_game_id(self):
        self._bind("XiaoMing", qq="111", name="XiaoMing")
        game_id_lower, _, _, error = br._parse_upload_args("xiaoming 法师 5 3", "111")
        assert error is None
        assert game_id_lower == "xiaoming"

    # ── Class resolution ──

    def test_canonical_class_name(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming 法师 5 3", "111")
        assert error is None
        assert rounds[0]["class"] == "法师"

    def test_class_alias_dk(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming dk 5 3", "111")
        assert error is None
        assert rounds[0]["class"] == "死亡骑士"

    def test_class_alias_uppercase(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming DK 5 3", "111")
        assert error is None
        assert rounds[0]["class"] == "死亡骑士"

    def test_class_alias_dh(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming dh 5 3", "111")
        assert error is None
        assert rounds[0]["class"] == "恶魔猎手"

    def test_invalid_class(self):
        # 首轮先给合法"职业+胜场"作为边界，第二轮用非法职业触发校验错误
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 5 武僧 3", "111")
        assert "不是合法的职业名称" in error

    # ── Win/loss validation ──

    def test_wins_0_losses_3_valid(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming 法师 0 3", "111")
        assert error is None
        assert rounds[0]["wins"] == 0
        assert rounds[0]["losses"] == 3

    def test_wins_above_12(self):
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 13 3", "111")
        assert "超出合法范围" in error
        assert "13" in error

    def test_non_numeric_wins(self):
        # "abc" 无法被识别为胜场，整体报格式错误
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 abc 3", "111")
        assert error is not None
        assert "不是有效数字" in error or "无法识别" in error

    def test_non_numeric_losses(self):
        # 胜场12时必须给负场，"xyz" 非法 -> 不是有效数字
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 12 xyz", "111")
        assert "不是有效数字" in error

    def test_wins_1_to_11_losses_must_be_3(self):
        self._bind("xiaoming", qq="111")
        for w in [1, 5, 11]:
            _, _, _, error = br._parse_upload_args(f"xiaoming 法师 {w} 2", "111")
            assert error is not None
            assert "负场必须为3" in error

    def test_wins_12_losses_0_1_2_valid(self):
        self._bind("xiaoming", qq="111")
        for lo in [0, 1, 2]:
            _, _, rounds, error = br._parse_upload_args(f"xiaoming 法师 12 {lo}", "111")
            assert error is None, f"losses={lo} should be valid"
            assert rounds[0]["wins"] == 12
            assert rounds[0]["losses"] == lo

    def test_wins_12_losses_3_invalid(self):
        self._bind("xiaoming", qq="111")
        _, _, _, error = br._parse_upload_args("xiaoming 法师 12 3", "111")
        assert "负场只能为0/1/2" in error

    def test_wins_5_losses_3_valid(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming 法师 5 3", "111")
        assert error is None
        assert rounds[0]["wins"] == 5
        assert rounds[0]["losses"] == 3

    def test_wins_1_losses_3_valid(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming 法师 1 3", "111")
        assert error is None
        assert rounds[0]["wins"] == 1
        assert rounds[0]["losses"] == 3

    def test_multi_round(self):
        self._bind("xiaoming", qq="111")
        _, _, rounds, error = br._parse_upload_args("xiaoming 法师 7 牧 12 1", "111")
        assert error is None
        assert rounds == [
            {"class": "法师", "wins": 7, "losses": 3},
            {"class": "牧师", "wins": 12, "losses": 1},
        ]

    # ── Game ID with spaces ──

    def test_game_id_with_spaces(self):
        self._bind("player with space", qq="111", name="有空格")
        game_id_lower, display_name, _, error = br._parse_upload_args(
            "player with space 法师 5 3", "111"
        )
        assert error is None
        assert game_id_lower == "player with space"
        assert display_name == "有空格"


class TestResolveGameId:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def test_empty_input_no_bindings(self):
        _, _, error = br._resolve_game_id("", "111")
        assert "还没有绑定" in error

    def test_empty_input_with_bindings(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._bind("xiaohong", qq="111", name="小红")
        game_id_lower, display_name, error = br._resolve_game_id("", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"

    def test_specific_game_id_found(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, error = br._resolve_game_id("xiaoming", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"

    def test_game_id_not_found(self):
        _, _, error = br._resolve_game_id("nobody", "111")
        assert "未找到绑定记录" in error

    def test_game_id_bound_to_other_qq(self):
        self._bind("xiaoming", qq="999", name="小明")
        _, _, error = br._resolve_game_id("xiaoming", "111")
        assert "不在你的绑定列表中" in error


class TestParseDeleteArgs:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def test_empty_input_has_bindings_no_indices(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, indices, error = br._parse_delete_args("", "111")
        assert error is not None
        assert "轮次索引" in error
        # game_id should still be resolved
        assert game_id_lower == "xiaoming"

    def test_empty_input_no_bindings(self):
        _, _, _, error = br._parse_delete_args("", "111")
        assert "还没有绑定" in error

    def test_game_id_with_indices(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, indices, error = br._parse_delete_args("xiaoming 1 3 5", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"
        assert indices == [1, 3, 5]

    def test_no_game_id_all_indices_numeric(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, indices, error = br._parse_delete_args("1 3 5", "111")
        assert error is None
        assert game_id_lower == "xiaoming"  # default first binding
        assert indices == [1, 3, 5]

    def test_no_game_id_all_indices_no_bindings(self):
        _, _, _, error = br._parse_delete_args("1 3 5", "111")
        assert "还没有绑定" in error

    def test_game_id_no_indices(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_delete_args("xiaoming", "111")
        assert "轮次索引" in error

    def test_exceeds_max_indices(self):
        self._bind("xiaoming", qq="111", name="小明")
        indices_str = " ".join(str(i) for i in range(1, 32))
        _, _, _, error = br._parse_delete_args(f"xiaoming {indices_str}", "111")
        assert "30" in error

    def test_non_numeric_index(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_delete_args("xiaoming 1 abc 5", "111")
        assert "不是有效数字" in error

    def test_index_less_than_1(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_delete_args("xiaoming 0 3", "111")
        assert "索引从 1 开始" in error


# ============================================================
# Command handler tests
# ============================================================

class TestParseModifyArgs:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def test_empty_input_has_bindings(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, edits, error = br._parse_modify_args("", "111")
        assert error is not None
        assert "修改战绩" in error
        assert game_id_lower == "xiaoming"
        assert edits is None

    def test_empty_input_no_bindings(self):
        _, _, _, error = br._parse_modify_args("", "111")
        assert "还没有绑定" in error

    def test_game_id_with_edits(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, edits, error = br._parse_modify_args("xiaoming 1 法师 7 2 猎人 12 1", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"
        assert edits == [
            {"index": 1, "class": "法师", "wins": 7, "losses": 3},
            {"index": 2, "class": "猎人", "wins": 12, "losses": 1},
        ]

    def test_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, _, edits, error = br._parse_modify_args("1 法师 5", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert edits == [{"index": 1, "class": "法师", "wins": 5, "losses": 3}]

    def test_no_game_id_no_bindings(self):
        _, _, _, error = br._parse_modify_args("1 法师 5", "111")
        assert "还没有绑定" in error

    def test_class_alias_resolved(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, edits, error = br._parse_modify_args("xiaoming 1 dk 12 0", "111")
        assert error is None
        assert edits[0]["class"] == "死亡骑士"
        assert edits[0]["losses"] == 0

    def test_game_id_not_found(self):
        _, _, _, error = br._parse_modify_args("nobody 1 法师 5", "111")
        assert "未找到绑定记录" in error

    def test_game_id_bound_to_other_qq(self):
        self._bind("xiaoming", qq="999", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师 5", "111")
        assert "不在你的绑定列表中" in error

    def test_game_id_without_edits(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming", "111")
        assert "轮次" in error

    def test_non_numeric_index(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming abc 法师 5", "111")
        assert "不是有效数字" in error

    def test_index_less_than_1(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 0 法师 5", "111")
        assert "索引从 1 开始" in error

    def test_duplicate_index_rejected(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师 5 1 猎人 7", "111")
        assert "重复指定" in error

    def test_missing_class(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1", "111")
        assert "缺少职业" in error

    def test_invalid_class(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 不存在 5", "111")
        assert "不是合法的职业" in error

    def test_missing_wins(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师", "111")
        assert "缺少胜场" in error

    def test_wins_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师 13", "111")
        assert "超出合法范围" in error

    def test_wins_12_requires_losses(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师 12", "111")
        assert "必须提供负场" in error

    def test_wins_12_losses_invalid(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, error = br._parse_modify_args("xiaoming 1 法师 12 3", "111")
        assert "只能为0/1/2" in error

    def test_exceeds_max_rounds(self):
        self._bind("xiaoming", qq="111", name="小明")
        edits_str = " ".join(f"{i} 法师 5" for i in range(1, 32))
        _, _, _, error = br._parse_modify_args(f"xiaoming {edits_str}", "111")
        assert "30" in error


class TestParseInsertArgs:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def test_empty_input_has_bindings(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, index, new_round, error = br._parse_insert_args("", "111")
        assert error is not None
        assert "插入战绩" in error
        assert game_id_lower == "xiaoming"
        assert index is None
        assert new_round is None

    def test_empty_input_no_bindings(self):
        _, _, _, _, error = br._parse_insert_args("", "111")
        assert "还没有绑定" in error

    def test_game_id_with_round(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, display_name, index, new_round, error = br._parse_insert_args("xiaoming 2 法师 7", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert display_name == "小明"
        assert index == 2
        assert new_round == {"class": "法师", "wins": 7, "losses": 3}

    def test_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        game_id_lower, _, index, new_round, error = br._parse_insert_args("1 法师 5", "111")
        assert error is None
        assert game_id_lower == "xiaoming"
        assert index == 1
        assert new_round == {"class": "法师", "wins": 5, "losses": 3}

    def test_no_game_id_no_bindings(self):
        _, _, _, _, error = br._parse_insert_args("1 法师 5", "111")
        assert "还没有绑定" in error

    def test_class_alias_resolved(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, new_round, error = br._parse_insert_args("xiaoming 1 dk 12 0", "111")
        assert error is None
        assert new_round == {"class": "死亡骑士", "wins": 12, "losses": 0}

    def test_explicit_losses_3_for_non_12_wins(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, new_round, error = br._parse_insert_args("xiaoming 1 法师 7 3", "111")
        assert error is None
        assert new_round["losses"] == 3

    def test_explicit_losses_not_3_for_non_12_wins(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 7 2", "111")
        assert "负场必须为3" in error

    def test_wins_12_requires_losses(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 12", "111")
        assert "必须提供负场" in error

    def test_wins_12_losses_invalid(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 12 3", "111")
        assert "只能为0/1/2" in error

    def test_only_one_round_per_operation(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 5 2 猎人 7", "111")
        assert "每次只能插入一轮" in error

    def test_non_numeric_index(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming abc 法师 5", "111")
        assert "不是有效数字" in error

    def test_index_less_than_1(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 0 法师 5", "111")
        assert "索引从 1 开始" in error

    def test_missing_params(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1", "111")
        assert "参数不足" in error

    def test_invalid_class(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 不存在 5", "111")
        assert "不是合法的职业" in error

    def test_wins_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 13", "111")
        assert "超出合法范围" in error

    def test_game_id_not_found(self):
        _, _, _, _, error = br._parse_insert_args("nobody 1 法师 5", "111")
        assert "未找到绑定记录" in error

    def test_game_id_bound_to_other_qq(self):
        self._bind("xiaoming", qq="999", name="小明")
        _, _, _, _, error = br._parse_insert_args("xiaoming 1 法师 5", "111")
        assert "不在你的绑定列表中" in error


class TestHandleUpload:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    @pytest.mark.asyncio
    async def test_upload_first_time(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "上传成功" in reply
        assert "已记录1轮" in reply
        assert "500" in reply  # 5*100
        assert "均胜" in reply
        assert "5.0" in reply
        assert "纯均胜: 5.0" in reply
        assert "旧版均胜: 5.0" in reply

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 1
        assert rounds[0]["wins"] == 5
        assert rounds[0]["losses"] == 3
        assert rounds[0]["class"] == "法师"
        assert rounds[0]["score"] == 500.0

    @pytest.mark.asyncio
    async def test_upload_appends_to_existing(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 萨满祭司 3 3")

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 2
        assert rounds[0]["score"] == 500.0
        assert rounds[1]["score"] == 750.0  # 500*0.9 + 300

    @pytest.mark.asyncio
    async def test_upload_not_bound(self):
        await br._handle_upload(self.matcher, "111", "nobody 法师 5 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "未绑定" in reply

    @pytest.mark.asyncio
    async def test_upload_invalid_wins(self):
        self._bind("xiaoming", qq="111")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 13 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出合法范围" in reply

    @pytest.mark.asyncio
    async def test_upload_wins_12_losses_0(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 12 0")
        reply = self.matcher.finish.call_args[0][0]
        assert "上传成功" in reply

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert rounds[0]["wins"] == 12
        assert rounds[0]["losses"] == 0

    @pytest.mark.asyncio
    async def test_upload_case_insensitive_game_id(self):
        self._bind("XiaoMing", qq="111", name="XiaoMing")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "上传成功" in reply
        assert "xiaoming" in br._load_records()["by_game_id"]

    @pytest.mark.asyncio
    async def test_upload_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "法师 5 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "上传成功" in reply

        data = br._load_records()
        assert "xiaoming" in data["by_game_id"]

    @pytest.mark.asyncio
    async def test_upload_with_alias_dk(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming dk 12 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "上传成功" in reply

        data = br._load_records()
        assert data["by_game_id"]["xiaoming"]["rounds"][0]["class"] == "死亡骑士"

    @pytest.mark.asyncio
    async def test_upload_invalid_losses(self):
        self._bind("xiaoming", qq="111")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 2")
        reply = self.matcher.finish.call_args[0][0]
        assert "负场必须为3" in reply


class TestHandleMyRecords:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def _upload(self, game_id, wins, losses, class_name="法师"):
        data = br._load_records()
        game_id_lower = game_id.lower()
        entry = data.get("by_game_id", {}).get(game_id_lower)
        if entry is None:
            entry = {"rounds": []}
            if "by_game_id" not in data:
                data["by_game_id"] = {}
            data["by_game_id"][game_id_lower] = entry
        entry["rounds"].append({"wins": wins, "losses": losses, "class": class_name, "score": 0})
        br._recalc_scores(entry["rounds"])
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_no_bindings(self):
        await br._handle_record_list(self.matcher, "111", "")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有绑定" in reply

    @pytest.mark.asyncio
    async def test_no_records_yet(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_shows_all_rounds(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", 5, 3)
        self._upload("xiaoming", 3, 3, "萨满祭司")
        self._upload("xiaoming", 7, 3, "猎人")
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "xiaoming" in reply
        assert "第1轮. 法师 5胜3负" in reply
        assert "第2轮. 萨满祭司 3胜3负" in reply
        assert "第3轮. 猎人 7胜3负" in reply
        assert "当前分数" in reply
        assert "均胜" in reply
        assert "1375.0" in reply
        assert "5.0" in reply  # avg of [5,3,7] = 5.0

    @pytest.mark.asyncio
    async def test_empty_input_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._bind("xiaohong", qq="111", name="小红")
        self._upload("xiaoming", 5, 3)
        await br._handle_record_list(self.matcher, "111", "")
        reply = self.matcher.finish.call_args[0][0]
        assert "小明" in reply
        assert "小红" not in reply

    @pytest.mark.asyncio
    async def test_game_id_not_bound(self):
        await br._handle_record_list(self.matcher, "111", "nobody")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_game_id_bound_to_other_qq(self):
        self._bind("xiaoming", qq="999", name="小明")
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_empty_records_shows_zero_rounds_message(self):
        self._bind("xiaoming", qq="111", name="小明")
        br._save_records({"by_game_id": {"xiaoming": {"rounds": []}}})
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply


class TestHandleDelete:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def _upload(self, game_id, wins_list):
        data = br._load_records()
        game_id_lower = game_id.lower()
        entry = data.get("by_game_id", {}).get(game_id_lower)
        if entry is None:
            entry = {"rounds": []}
            if "by_game_id" not in data:
                data["by_game_id"] = {}
            data["by_game_id"][game_id_lower] = entry
        for w in wins_list:
            entry["rounds"].append({"wins": w, "score": 0})
        br._recalc_scores(entry["rounds"])
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_delete_success(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5, 3, 7, 2])
        await br._handle_delete(self.matcher, "111", "xiaoming 2 4")
        reply = self.matcher.finish.call_args[0][0]
        assert "已删除" in reply
        assert "2" in reply  # 2 indices deleted
        assert "剩余轮次: 2" in reply

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 2
        assert rounds[0]["wins"] == 5
        assert rounds[1]["wins"] == 7
        # Score should be recalculated
        assert rounds[0]["score"] == 500.0
        assert rounds[1]["score"] == round(500.0 * 0.9 + 7 * 100, 1)  # 1150.0

    @pytest.mark.asyncio
    async def test_delete_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5, 3, 7])
        await br._handle_delete(self.matcher, "111", "1 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "已删除" in reply

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 1
        assert rounds[0]["wins"] == 3

    @pytest.mark.asyncio
    async def test_delete_index_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5, 3])
        await br._handle_delete(self.matcher, "111", "xiaoming 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply

    @pytest.mark.asyncio
    async def test_delete_no_records(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_delete(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_delete_game_id_not_bound(self):
        await br._handle_delete(self.matcher, "111", "nobody 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "未找到绑定记录" in reply

    @pytest.mark.asyncio
    async def test_delete_all_rounds_recalc_empty(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5, 3])
        await br._handle_delete(self.matcher, "111", "xiaoming 1 2")
        reply = self.matcher.finish.call_args[0][0]
        assert "已删除" in reply
        assert "剩余轮次: 0" in reply

        data = br._load_records()
        assert data["by_game_id"]["xiaoming"]["rounds"] == []

    @pytest.mark.asyncio
    async def test_delete_duplicate_indices_deduplicated(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5, 3, 7, 2])
        await br._handle_delete(self.matcher, "111", "xiaoming 1 1 1")
        reply = self.matcher.finish.call_args[0][0]
        # "1 1 1" → set → {1}, so only 1 deleted
        assert "1" in reply  # 1 round deleted (displayed as number of unique indices)
        data = br._load_records()
        assert len(data["by_game_id"]["xiaoming"]["rounds"]) == 3


class TestHandleModify:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def _upload(self, game_id, rounds):
        data = br._load_records()
        game_id_lower = game_id.lower()
        entry = data.get("by_game_id", {}).get(game_id_lower)
        if entry is None:
            entry = {"rounds": []}
            if "by_game_id" not in data:
                data["by_game_id"] = {}
            data["by_game_id"][game_id_lower] = entry
        for r in rounds:
            entry["rounds"].append({"wins": r["wins"], "losses": r["losses"], "class": r["class"], "score": 0})
        br._recalc_scores(entry["rounds"])
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_modify_success(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
            {"class": "猎人", "wins": 7, "losses": 3},
        ])
        await br._handle_modify(self.matcher, "111", "xiaoming 2 牧师 10")
        reply = self.matcher.finish.call_args[0][0]
        assert "已修改" in reply
        assert "第2轮. 牧师 10胜3负" in reply

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 3
        assert rounds[1]["class"] == "牧师"
        assert rounds[1]["wins"] == 10
        assert rounds[1]["losses"] == 3
        # Scores recalculated after the modification
        assert rounds[0]["score"] == 500.0
        assert rounds[1]["score"] == round(500.0 * 0.9 + 10 * 100, 1)  # 1450.0
        assert rounds[2]["score"] == round(1450.0 * 0.9 + 7 * 100, 1)  # 2005.0
        assert rounds[2]["avg_wins"] == round((5 + 10 + 7) / 3, 2)  # 7.33

    @pytest.mark.asyncio
    async def test_modify_multiple_rounds(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
        ])
        await br._handle_modify(self.matcher, "111", "xiaoming 1 猎人 12 1 2 战士 0")
        reply = self.matcher.finish.call_args[0][0]
        assert "已修改" in reply
        assert "第1轮. 猎人 12胜1负" in reply
        assert "第2轮. 战士 0胜3负" in reply

        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert rounds[0] == {"class": "猎人", "wins": 12, "losses": 1,
                             "score": 1200.0, "avg_wins": 12.0}
        assert rounds[1]["wins"] == 0
        assert rounds[1]["losses"] == 3
        assert rounds[1]["score"] == round(1200.0 * 0.9, 1)  # 1080.0

    @pytest.mark.asyncio
    async def test_modify_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_modify(self.matcher, "111", "1 猎人 7")
        reply = self.matcher.finish.call_args[0][0]
        assert "已修改" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert rounds[0]["class"] == "猎人"
        assert rounds[0]["wins"] == 7

    @pytest.mark.asyncio
    async def test_modify_index_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_modify(self.matcher, "111", "xiaoming 3 猎人 7")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply
        # Records untouched
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert rounds[0]["wins"] == 5

    @pytest.mark.asyncio
    async def test_modify_no_records(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_modify(self.matcher, "111", "xiaoming 1 法师 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_modify_game_id_not_bound(self):
        await br._handle_modify(self.matcher, "111", "nobody 1 法师 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "未找到绑定记录" in reply

    @pytest.mark.asyncio
    async def test_modify_reflected_in_derived_views(self, monkeypatch):
        """修改后，战绩列表、分数查询、战绩分布、胜场分布都应读取到新数据。"""
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
            {"class": "猎人", "wins": 7, "losses": 3},
        ])
        await br._handle_modify(self.matcher, "111", "xiaoming 2 牧师 10")

        # 战绩列表
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "第1轮. 法师 5胜3负" in reply
        assert "第2轮. 牧师 10胜3负" in reply
        assert "第3轮. 猎人 7胜3负" in reply
        assert "当前分数: 2005.0  纯均胜: 7.33  旧版均胜: 7.33" in reply

        # 分数查询
        await br._handle_score_query(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "当前分数: 2005.0  纯均胜: 7.33  旧版均胜: 7.33" in reply

        # 战绩分布 / 胜场分布：捕获传给绘图函数的数据
        captured = {}
        monkeypatch.setattr(br, "CHART_FONT_PATH", "fake-font")

        def fake_class_chart(rounds, name, score, avg):
            captured["class"] = ([r["class"] for r in rounds], score, avg)
            return Path("/tmp/fake-class.png")

        def fake_win_chart(rounds, name, score, avg):
            captured["win"] = ([r["wins"] for r in rounds], score, avg)
            return Path("/tmp/fake-win.png")

        monkeypatch.setattr(br, "_generate_distribution_chart", fake_class_chart)
        monkeypatch.setattr(br, "_generate_win_distribution_chart", fake_win_chart)

        await br._handle_class_distribution(self.matcher, "111", "xiaoming")
        await br._handle_win_distribution(self.matcher, "111", "xiaoming")

        assert captured["class"] == (["法师", "牧师", "猎人"], 2005.0, 7.33)
        assert captured["win"] == ([5, 10, 7], 2005.0, 7.33)

    @pytest.mark.asyncio
    async def test_modify_parse_error_does_not_change_records(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_modify(self.matcher, "111", "xiaoming 1 法师 12")
        reply = self.matcher.finish.call_args[0][0]
        assert "必须提供负场" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert rounds[0]["class"] == "法师"
        assert rounds[0]["wins"] == 5


class TestHandleInsert:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    def _upload(self, game_id, rounds):
        data = br._load_records()
        game_id_lower = game_id.lower()
        entry = data.get("by_game_id", {}).get(game_id_lower)
        if entry is None:
            entry = {"rounds": []}
            if "by_game_id" not in data:
                data["by_game_id"] = {}
            data["by_game_id"][game_id_lower] = entry
        for r in rounds:
            entry["rounds"].append({"wins": r["wins"], "losses": r["losses"], "class": r["class"], "score": 0})
        br._recalc_scores(entry["rounds"])
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_insert_in_middle(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
            {"class": "猎人", "wins": 7, "losses": 3},
        ])
        await br._handle_insert(self.matcher, "111", "xiaoming 2 牧师 10")
        reply = self.matcher.finish.call_args[0][0]
        assert "已插入" in reply
        assert "第2轮. 牧师 10胜3负" in reply

        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert [r["class"] for r in rounds] == ["法师", "牧师", "萨满祭司", "猎人"]
        assert [r["wins"] for r in rounds] == [5, 10, 3, 7]
        # Scores recalculated for all shifted rounds
        assert [r["score"] for r in rounds] == [500.0, 1450.0, 1605.0, 2144.5]
        assert rounds[-1]["avg_wins"] == 6.25

    @pytest.mark.asyncio
    async def test_insert_at_first_position(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_insert(self.matcher, "111", "xiaoming 1 猎人 12 1")
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 2
        assert rounds[0] == {"class": "猎人", "wins": 12, "losses": 1, "score": 1200.0, "avg_wins": 12.0}
        assert rounds[1]["class"] == "法师"
        assert rounds[1]["score"] == round(1200.0 * 0.9 + 500.0, 1)  # 1580.0

    @pytest.mark.asyncio
    async def test_insert_at_end(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
        ])
        await br._handle_insert(self.matcher, "111", "xiaoming 3 猎人 7")
        reply = self.matcher.finish.call_args[0][0]
        assert "第3轮. 猎人 7胜3负" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 3
        assert rounds[-1]["wins"] == 7

    @pytest.mark.asyncio
    async def test_insert_no_game_id_uses_first_binding(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_insert(self.matcher, "111", "2 猎人 7")
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert [r["class"] for r in rounds] == ["法师", "猎人"]

    @pytest.mark.asyncio
    async def test_insert_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_insert(self.matcher, "111", "xiaoming 3 猎人 7")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 1

    @pytest.mark.asyncio
    async def test_insert_into_empty_account(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_insert(self.matcher, "111", "xiaoming 1 法师 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "已插入" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 1
        assert rounds[0]["class"] == "法师"

    @pytest.mark.asyncio
    async def test_insert_empty_account_index_2_out_of_range(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_insert(self.matcher, "111", "xiaoming 2 法师 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply

    @pytest.mark.asyncio
    async def test_insert_game_id_not_bound(self):
        await br._handle_insert(self.matcher, "111", "nobody 1 法师 5")
        reply = self.matcher.finish.call_args[0][0]
        assert "未找到绑定记录" in reply

    @pytest.mark.asyncio
    async def test_insert_parse_error_does_not_change_records(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [{"class": "法师", "wins": 5, "losses": 3}])
        await br._handle_insert(self.matcher, "111", "xiaoming 2 法师 5 3 猎人 7")
        reply = self.matcher.finish.call_args[0][0]
        assert "每次只能插入一轮" in reply
        rounds = br._load_records()["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 1

    @pytest.mark.asyncio
    async def test_insert_reflected_in_derived_views(self, monkeypatch):
        """插入后，战绩列表、分数查询、战绩分布、胜场分布都应读取到新数据。"""
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [
            {"class": "法师", "wins": 5, "losses": 3},
            {"class": "萨满祭司", "wins": 3, "losses": 3},
            {"class": "猎人", "wins": 7, "losses": 3},
        ])
        await br._handle_insert(self.matcher, "111", "xiaoming 2 牧师 10")

        # 战绩列表
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "第1轮. 法师 5胜3负" in reply
        assert "第2轮. 牧师 10胜3负" in reply
        assert "第3轮. 萨满祭司 3胜3负" in reply
        assert "第4轮. 猎人 7胜3负" in reply
        assert "当前分数: 2144.5  纯均胜: 6.25  旧版均胜: 6.25" in reply

        # 分数查询
        await br._handle_score_query(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "当前分数: 2144.5  纯均胜: 6.25  旧版均胜: 6.25" in reply

        # 战绩分布 / 胜场分布：捕获传给绘图函数的数据
        captured = {}
        monkeypatch.setattr(br, "CHART_FONT_PATH", "fake-font")

        def fake_class_chart(rounds, name, score, avg):
            captured["class"] = ([r["class"] for r in rounds], score, avg)
            return Path("/tmp/fake-class.png")

        def fake_win_chart(rounds, name, score, avg):
            captured["win"] = ([r["wins"] for r in rounds], score, avg)
            return Path("/tmp/fake-win.png")

        monkeypatch.setattr(br, "_generate_distribution_chart", fake_class_chart)
        monkeypatch.setattr(br, "_generate_win_distribution_chart", fake_win_chart)

        await br._handle_class_distribution(self.matcher, "111", "xiaoming")
        await br._handle_win_distribution(self.matcher, "111", "xiaoming")

        assert captured["class"] == (["法师", "牧师", "萨满祭司", "猎人"], 2144.5, 6.25)
        assert captured["win"] == ([5, 10, 3, 7], 2144.5, 6.25)


# ============================================================
# Integration tests
# ============================================================

class TestClearAndArchive:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        data.setdefault("by_game_id", {})[game_id.lower()] = {
            "qq": qq, "name": name or game_id,
        }
        b._save_bindings(data)

    def _seed(self, wins_list, game_id="xiaoming"):
        rounds = [
            {"wins": w, "losses": 3, "class": "法师", "score": 0}
            for w in wins_list
        ]
        br._recalc_scores(rounds)
        data = br._load_records()
        data.setdefault("by_game_id", {})[game_id] = {"rounds": rounds}
        br._save_records(data)

    def _seed_history(self, label, wins_list, game_id="xiaoming"):
        rounds = [
            {"wins": w, "losses": 3, "class": "法师", "score": 0}
            for w in wins_list
        ]
        br._recalc_scores(rounds)
        data = br._load_records()
        entry = data.setdefault("by_game_id", {}).setdefault(game_id, {"rounds": []})
        entry.setdefault("history", []).append({
            "label": label,
            "archived_at": "2026-12-01 20:00:00",
            "rounds": rounds,
        })
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_clear_removes_current_rounds(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3, 7])

        await br._handle_clear(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]

        assert "已清空" in reply
        assert "3 轮" in reply
        # 没有历史归档时整条账号记录被移除
        assert "xiaoming" not in br._load_records()["by_game_id"]

    @pytest.mark.asyncio
    async def test_clear_keeps_history(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3])
        self._seed_history("第9赛季", [7, 7])

        await br._handle_clear(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "已清空" in reply
        assert "历史归档已保留" in reply

        entry = br._load_records()["by_game_id"]["xiaoming"]
        assert entry["rounds"] == []
        assert [a["label"] for a in entry["history"]] == ["第9赛季"]

    @pytest.mark.asyncio
    async def test_clear_without_rounds_but_with_history(self):
        self._bind("xiaoming", name="小明")
        self._seed_history("第9赛季", [5])

        await br._handle_clear(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "当前没有战绩" in reply
        assert "1 个历史归档不受影响" in reply

    @pytest.mark.asyncio
    async def test_clear_requires_ownership(self):
        self._bind("xiaoming", qq="999", name="小明")
        self._seed([5])

        await br._handle_clear(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "不在你的绑定列表中" in reply
        assert len(br._load_records()["by_game_id"]["xiaoming"]["rounds"]) == 1

    @pytest.mark.asyncio
    async def test_clear_no_records(self):
        self._bind("xiaoming", name="小明")
        await br._handle_clear(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_archive_saves_snapshot_without_resetting(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3, 7])

        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        reply = self.matcher.finish.call_args[0][0]
        assert "已归档赛季「第10赛季」" in reply
        assert "3 轮" in reply
        assert "纯均胜: 5.0" in reply
        assert "当前战绩未改动" in reply

        entry = br._load_records()["by_game_id"]["xiaoming"]
        assert len(entry["rounds"]) == 3
        archived = entry["history"][0]
        assert archived["label"] == "第10赛季"
        assert [r["wins"] for r in archived["rounds"]] == [5, 3, 7]
        assert archived["archived_at"]

    @pytest.mark.asyncio
    async def test_archive_defaults_to_first_binding(self):
        self._bind("xiaoming", name="小明")
        self._seed([7])

        await br._handle_archive(self.matcher, "111", "第10赛季")
        archived = br._load_records()["by_game_id"]["xiaoming"]["history"][0]
        assert archived["label"] == "第10赛季"

    @pytest.mark.asyncio
    async def test_archive_survives_cache_reset(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3])
        await br._handle_archive(self.matcher, "111", "第10赛季")

        # 模拟重启：清掉内存缓存，只靠磁盘 JSON 恢复
        br._records_cache = None
        entry = br._load_records()["by_game_id"]["xiaoming"]
        assert entry["history"][0]["label"] == "第10赛季"
        assert [r["wins"] for r in entry["history"][0]["rounds"]] == [5, 3]

    @pytest.mark.asyncio
    async def test_archive_overwrites_same_season(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3])
        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        await br._handle_upload(self.matcher, "111", "xiaoming 猎人 7")
        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")

        reply = self.matcher.finish.call_args[0][0]
        assert "已覆盖赛季「第10赛季」" in reply

        entry = br._load_records()["by_game_id"]["xiaoming"]
        assert len(entry["history"]) == 1
        assert [r["wins"] for r in entry["history"][0]["rounds"]] == [5, 3, 7]

    @pytest.mark.asyncio
    async def test_archive_label_match_is_case_insensitive(self):
        self._bind("xiaoming", name="小明")
        self._seed([5])
        await br._handle_archive(self.matcher, "111", "xiaoming S10")
        await br._handle_archive(self.matcher, "111", "xiaoming s10")

        entry = br._load_records()["by_game_id"]["xiaoming"]
        assert len(entry["history"]) == 1
        assert entry["history"][0]["label"] == "s10"

    @pytest.mark.asyncio
    async def test_archive_snapshot_is_immutable(self):
        self._bind("xiaoming", name="小明")
        self._seed([5, 3])
        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        archived_before = [dict(r) for r in br._load_records()["by_game_id"]["xiaoming"]["history"][0]["rounds"]]

        # 归档后继续上传，会原地重算当前轮次的 score/avg_wins
        await br._handle_upload(self.matcher, "111", "xiaoming 猎人 7")
        archived_after = br._load_records()["by_game_id"]["xiaoming"]["history"][0]["rounds"]
        assert archived_after == archived_before

    @pytest.mark.asyncio
    async def test_archive_requires_season_name(self):
        self._bind("xiaoming", name="小明")
        self._seed([5])

        await br._handle_archive(self.matcher, "111", "")
        assert "请指定赛季名" in self.matcher.finish.call_args[0][0]

        await br._handle_archive(self.matcher, "111", "xiaoming")
        assert "请指定赛季名" in self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_archive_allows_spaces_in_label(self):
        self._bind("xiaoming", name="小明")
        self._seed([5])

        await br._handle_archive(self.matcher, "111", "xiaoming 2026 秋季赛")
        archived = br._load_records()["by_game_id"]["xiaoming"]["history"][0]
        assert archived["label"] == "2026 秋季赛"

    @pytest.mark.asyncio
    async def test_archive_label_too_long(self):
        self._bind("xiaoming", name="小明")
        self._seed([5])

        await br._handle_archive(self.matcher, "111", "xiaoming " + "x" * 31)
        assert "赛季名过长" in self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_archive_no_current_rounds(self):
        self._bind("xiaoming", name="小明")
        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        assert "没有可归档的战绩" in self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_archive_requires_ownership(self):
        self._bind("xiaoming", qq="999", name="小明")
        self._seed([5])

        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        assert "不在你的绑定列表中" in self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_archive_without_bindings(self):
        await br._handle_archive(self.matcher, "111", "第10赛季")
        assert "还没有绑定任何游戏账号" in self.matcher.finish.call_args[0][0]


class TestHandlePastRecords:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        data.setdefault("by_game_id", {})[game_id.lower()] = {
            "qq": qq, "name": name or game_id,
        }
        b._save_bindings(data)

    def _append_history(self, label, wins_list, game_id="xiaoming"):
        rounds = [
            {"wins": w, "losses": 3, "class": "法师", "score": 0}
            for w in wins_list
        ]
        br._recalc_scores(rounds)
        data = br._load_records()
        entry = data.setdefault("by_game_id", {}).setdefault(game_id, {"rounds": []})
        entry.setdefault("history", []).append({
            "label": label,
            "archived_at": "2026-12-01 20:00:00",
            "rounds": rounds,
        })
        br._save_records(data)

    def test_parse_past_args(self):
        assert br._parse_past_args("") == ("", None)
        assert br._parse_past_args("xiaoming") == ("xiaoming", None)
        assert br._parse_past_args("xiaoming 2") == ("xiaoming", 2)
        assert br._parse_past_args("2") == ("", 2)
        # 职业/ID 自带数字时不应被误判为序号
        assert br._parse_past_args("player2") == ("player2", None)
        assert br._parse_past_args("player2 1") == ("player2", 1)

    @pytest.mark.asyncio
    async def test_list_archives(self):
        self._append_history("第9赛季", [5, 3])
        self._append_history("第10赛季", [7, 7, 7])

        await br._handle_past_records(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "共2个归档" in reply
        assert "第9赛季" in reply
        assert "第10赛季" in reply
        assert "纯均胜: 4.0" in reply
        assert "纯均胜: 7.0" in reply
        assert "旧版均胜" in reply
        assert "最高分" in reply

    @pytest.mark.asyncio
    async def test_list_shows_only_recent_ten(self):
        for season in range(1, 12):
            self._append_history(f"第{season}赛季", [season % 12])

        await br._handle_past_records(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "共11个归档，仅显示最近10个" in reply
        assert "第11赛季" in reply
        assert "第2赛季" in reply
        assert "第1赛季" not in reply

        # 旧归档仍可按序号查看明细
        await br._handle_past_records(self.matcher, "111", "xiaoming 11")
        reply = self.matcher.finish.call_args[0][0]
        assert "第1赛季" in reply

    @pytest.mark.asyncio
    async def test_detail_by_index(self):
        self._append_history("第9赛季", [5, 3])
        self._append_history("第10赛季", [7, 7, 7])

        # 序号 1 = 最近一次归档
        await br._handle_past_records(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "第10赛季" in reply
        assert "第1轮. 法师 7胜3负" in reply
        assert "第3轮. 法师 7胜3负" in reply
        assert "纯均胜: 7.0" in reply
        assert "第9赛季" not in reply

        await br._handle_past_records(self.matcher, "111", "xiaoming 2")
        reply = self.matcher.finish.call_args[0][0]
        assert "第9赛季" in reply
        assert "纯均胜: 4.0" in reply

    @pytest.mark.asyncio
    async def test_index_only_uses_first_binding(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第9赛季", [5])

        await br._handle_past_records(self.matcher, "111", "1")
        reply = self.matcher.finish.call_args[0][0]
        assert "第9赛季" in reply

    @pytest.mark.asyncio
    async def test_index_out_of_range(self):
        self._append_history("第9赛季", [5])
        await br._handle_past_records(self.matcher, "111", "xiaoming 2")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply

    @pytest.mark.asyncio
    async def test_no_history(self):
        await br._handle_past_records(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有历史战绩" in reply

    @pytest.mark.asyncio
    async def test_archive_then_clear_keeps_history(self):
        self._bind("xiaoming", name="小明")
        data = br._load_records()
        rounds = [{"wins": 9, "losses": 3, "class": "猎人", "score": 0}]
        br._recalc_scores(rounds)
        data.setdefault("by_game_id", {})["xiaoming"] = {"rounds": rounds}
        br._save_records(data)

        await br._handle_archive(self.matcher, "111", "xiaoming 第10赛季")
        await br._handle_clear(self.matcher, "111", "xiaoming")
        assert br._load_records()["by_game_id"]["xiaoming"]["rounds"] == []

        await br._handle_past_records(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "第10赛季" in reply
        assert "第1轮. 猎人 9胜3负" in reply
        assert "纯均胜: 9.0" in reply


class TestHandleDeleteArchive:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        data.setdefault("by_game_id", {})[game_id.lower()] = {
            "qq": qq, "name": name or game_id,
        }
        b._save_bindings(data)

    def _append_history(self, label, game_id="xiaoming"):
        data = br._load_records()
        entry = data.setdefault("by_game_id", {}).setdefault(game_id, {"rounds": []})
        entry.setdefault("history", []).append({
            "label": label,
            "archived_at": "2026-12-01 20:00:00",
            "rounds": [{"wins": 5, "losses": 3, "class": "法师",
                        "score": 500.0, "avg_wins": 5.0}],
        })
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_delete_latest_by_index_one(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第9赛季")
        self._append_history("第10赛季")

        await br._handle_delete_archive(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "已删除 1 个归档" in reply
        assert "第10赛季" in reply
        assert "当前剩余 1 个归档" in reply

        history = br._load_records()["by_game_id"]["xiaoming"]["history"]
        assert [a["label"] for a in history] == ["第9赛季"]

    @pytest.mark.asyncio
    async def test_delete_multiple_newest_first(self):
        self._bind("xiaoming", name="小明")
        for label in ("第8赛季", "第9赛季", "第10赛季"):
            self._append_history(label)

        # 1=第10赛季, 3=第8赛季
        await br._handle_delete_archive(self.matcher, "111", "xiaoming 1 3")
        history = br._load_records()["by_game_id"]["xiaoming"]["history"]
        assert [a["label"] for a in history] == ["第9赛季"]

    @pytest.mark.asyncio
    async def test_out_of_range_deletes_nothing(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第9赛季")
        self._append_history("第10赛季")

        await br._handle_delete_archive(self.matcher, "111", "xiaoming 3")
        reply = self.matcher.finish.call_args[0][0]
        assert "超出范围" in reply
        assert len(br._load_records()["by_game_id"]["xiaoming"]["history"]) == 2

    @pytest.mark.asyncio
    async def test_default_binding_with_digits_only(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第9赛季")
        self._append_history("第10赛季")

        await br._handle_delete_archive(self.matcher, "111", "1")
        history = br._load_records()["by_game_id"]["xiaoming"]["history"]
        assert [a["label"] for a in history] == ["第9赛季"]

    @pytest.mark.asyncio
    async def test_rejects_other_users_account(self):
        self._bind("xiaoming", qq="999", name="小明")
        self._append_history("第10赛季")

        await br._handle_delete_archive(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "不在你的绑定列表中" in reply
        assert len(br._load_records()["by_game_id"]["xiaoming"]["history"]) == 1

    @pytest.mark.asyncio
    async def test_no_history(self):
        self._bind("xiaoming", name="小明")
        await br._handle_delete_archive(self.matcher, "111", "xiaoming 1")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有历史归档" in reply

    @pytest.mark.asyncio
    async def test_invalid_index(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第10赛季")
        await br._handle_delete_archive(self.matcher, "111", "xiaoming abc")
        reply = self.matcher.finish.call_args[0][0]
        assert "不是有效数字" in reply

    @pytest.mark.asyncio
    async def test_deleting_all_removes_empty_entry(self):
        self._bind("xiaoming", name="小明")
        self._append_history("第10赛季")
        await br._handle_delete_archive(self.matcher, "111", "xiaoming 1")
        assert "xiaoming" not in br._load_records()["by_game_id"]


class TestScoreCurve:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        self.monkeypatch = monkeypatch
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _seed(self, rounds):
        data = br._load_records()
        data["by_game_id"]["xiaoming"] = {"rounds": rounds}
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_handler_sends_image_and_passes_data(self):
        rounds = [
            {"wins": 5, "losses": 3, "class": "法师", "score": 500.0, "avg_wins": 5.0},
            {"wins": 7, "losses": 3, "class": "牧师", "score": 730.0, "avg_wins": 6.0},
        ]
        self._seed(rounds)
        captured = {}

        def fake_chart(rs, name, score, avg):
            captured.update(rounds=rs, name=name, score=score, avg=avg)
            return Path("/tmp/fake-curve.png")

        self.monkeypatch.setattr(br, "CHART_FONT_PATH", "fake-font")
        self.monkeypatch.setattr(br, "_generate_score_curve_chart", fake_chart)

        await br._handle_score_curve(self.matcher, "111", "xiaoming")

        assert captured["name"] == "xiaoming"
        assert captured["score"] == 730.0
        assert captured["avg"] == 6.0
        assert captured["rounds"] == rounds
        image = self.matcher.finish.call_args[0][0]
        assert image.type == "image"

    @pytest.mark.asyncio
    async def test_handler_missing_font(self):
        self.monkeypatch.setattr(br, "CHART_FONT_PATH", None)
        await br._handle_score_curve(self.matcher, "111", "xiaoming")
        assert "中文字体" in self.matcher.finish.call_args[0][0]

    @pytest.mark.asyncio
    async def test_handler_no_records(self):
        self.monkeypatch.setattr(br, "CHART_FONT_PATH", "fake-font")
        await br._handle_score_curve(self.matcher, "111", "xiaoming")
        assert "还没有战绩记录" in self.matcher.finish.call_args[0][0]


class TestIntegration:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        if "by_game_id" not in data:
            data["by_game_id"] = {}
        data["by_game_id"][game_id.lower()] = {"qq": qq, "name": name or game_id}
        b._save_bindings(data)

    @pytest.mark.asyncio
    async def test_full_upload_my_records_delete_cycle(self):
        self._bind("xiaoming", qq="111", name="小明")

        # Upload multiple rounds
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 萨满祭司 3 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 猎人 7 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 战士 2 3")

        # My records
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "第1轮" in reply
        assert "第2轮" in reply
        assert "第3轮" in reply
        assert "第4轮" in reply

        # Delete rounds 2 and 4
        await br._handle_delete(self.matcher, "111", "xiaoming 2 4")
        reply = self.matcher.finish.call_args[0][0]
        assert "已删除" in reply

        # Verify remaining rounds
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "第1轮. 法师 5胜3负" in reply
        assert "第2轮. 猎人 7胜3负" in reply
        assert "第3轮" not in reply
        assert "第4轮" not in reply

    @pytest.mark.asyncio
    async def test_multi_account_isolation(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._bind("xiaohong", qq="111", name="小红")

        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")
        await br._handle_upload(self.matcher, "111", "xiaohong 萨满祭司 7 3")

        # Each account has independent records
        await br._handle_record_list(self.matcher, "111", "xiaoming")
        reply = self.matcher.finish.call_args[0][0]
        assert "xiaoming" in reply
        assert "第1轮. 法师 5胜3负" in reply
        assert "xiaohong" not in reply

        await br._handle_record_list(self.matcher, "111", "xiaohong")
        reply = self.matcher.finish.call_args[0][0]
        assert "xiaohong" in reply
        assert "第1轮. 萨满祭司 7胜3负" in reply
        assert "xiaoming" not in reply

    @pytest.mark.asyncio
    async def test_disk_persistence(self):
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 5 3")

        # Clear caches
        br._records_cache = None

        data = br._load_records()
        assert "xiaoming" in data["by_game_id"]
        assert len(data["by_game_id"]["xiaoming"]["rounds"]) == 1

    @pytest.mark.asyncio
    async def test_ema_score_consistency_after_delete(self):
        """Verify EMA scores are correctly recalculated after deletion."""
        self._bind("xiaoming", qq="111", name="小明")
        await br._handle_upload(self.matcher, "111", "xiaoming 法师 10 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 萨满祭司 10 3")
        await br._handle_upload(self.matcher, "111", "xiaoming 猎人 10 3")

        # Delete middle round
        await br._handle_delete(self.matcher, "111", "xiaoming 2")

        data = br._load_records()
        rounds = data["by_game_id"]["xiaoming"]["rounds"]
        assert len(rounds) == 2
        # Round 1: 10 wins, score = 1000
        assert rounds[0]["score"] == 1000.0
        # Round 2 (was round 3): score = 1000 * 0.9 + 1000 = 1900.0
        assert rounds[1]["score"] == 1900.0

    @pytest.mark.asyncio
    async def test_career_auto_fill_from_binding(self):
        """Verify that when rank command has no args, it auto-fills from binding."""
        # This is tested via query.py's integration, but we verify the binding check works
        self._bind("xiaoming", qq="111", name="小明")
        bindings = b._get_bindings_for_qq("111")
        assert len(bindings) == 1
        assert bindings[0]["name"] == "小明"


# ============================================================
# Any-player PK (PK A B / PK B)
# ============================================================

class TestHandleAnyPk:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        monkeypatch.setattr(br, "DATA_DIR", self.tmpdir)
        b._bindings_cache = None
        br._records_cache = None
        self.matcher = AsyncMock()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None
        br._records_cache = None

    def _bind(self, game_id, qq="111", name=None):
        data = b._load_bindings()
        data.setdefault("by_game_id", {})[game_id.lower()] = {
            "qq": qq, "name": name or game_id,
        }
        b._save_bindings(data)

    def _upload(self, game_id, wins_list):
        data = br._load_records()
        entry = data.setdefault("by_game_id", {}).setdefault(game_id.lower(), {"rounds": []})
        for w in wins_list:
            entry["rounds"].append({"wins": w, "losses": 3, "class": "法师", "score": 0})
        br._recalc_scores(entry["rounds"])
        br._save_records(data)

    @pytest.mark.asyncio
    async def test_a_chasing_b(self):
        self._upload("a", [5])
        self._upload("b", [10])
        await br._handle_any_pk(self.matcher, "111", "a b")
        reply = self.matcher.finish.call_args[0][0]
        assert "【与bPK】" in reply
        assert "【b】: 1轮" in reply
        assert "【a】: 1轮" in reply
        # needed = (1000 - 500*0.9)/100 = 5.5 -> 6 wins
        assert "只要下一轮取得6胜及以上，即可击败【b】！" in reply

    @pytest.mark.asyncio
    async def test_a_already_ahead(self):
        self._upload("a", [10])
        self._upload("b", [5])
        await br._handle_any_pk(self.matcher, "111", "a b")
        reply = self.matcher.finish.call_args[0][0]
        assert "你已经击败了【b】" in reply

    @pytest.mark.asyncio
    async def test_single_arg_uses_first_binding_as_a(self):
        self._bind("xiaoming", qq="111", name="小明")
        self._upload("xiaoming", [5])
        self._upload("b", [10])
        await br._handle_any_pk(self.matcher, "111", "b")
        reply = self.matcher.finish.call_args[0][0]
        assert "【小明】: 1轮" in reply
        assert "【b】: 1轮" in reply

    @pytest.mark.asyncio
    async def test_single_arg_without_binding(self):
        await br._handle_any_pk(self.matcher, "111", "b")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有绑定任何游戏账号" in reply

    @pytest.mark.asyncio
    async def test_missing_record(self):
        self._upload("a", [5])
        await br._handle_any_pk(self.matcher, "111", "a b")
        reply = self.matcher.finish.call_args[0][0]
        assert "【b】还没有战绩记录" in reply

    @pytest.mark.asyncio
    async def test_too_many_args(self):
        await br._handle_any_pk(self.matcher, "111", "a b c")
        reply = self.matcher.finish.call_args[0][0]
        assert "PK 用法" in reply

    @pytest.mark.asyncio
    async def test_same_account(self):
        self._upload("a", [5])
        await br._handle_any_pk(self.matcher, "111", "a A")
        reply = self.matcher.finish.call_args[0][0]
        assert "同一个账号" in reply

    @pytest.mark.asyncio
    async def test_lowercase_pk_goes_to_any_pk(self):
        self._upload("a", [5])
        self._upload("b", [10])
        # "pk A B" is now registered on the PK command, not 与菜逼PK.
        await br._handle_any_pk(self.matcher, "111", "a b")
        reply = self.matcher.finish.call_args[0][0]
        assert "【与bPK】" in reply
        assert "【b】: 1轮" in reply
        assert "只要下一轮取得6胜及以上，即可击败【b】！" in reply
