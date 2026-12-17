import json
import time
import tempfile
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Import the module under test
from arena_bot_cn.plugins import query as q


# ============================================================
# parse_args — 参数解析
# ============================================================

class TestParseArgsNew:
    """新版地下竞技场 (is_old=False)"""

    def test_empty_input(self):
        sid, limit, name, player_names = q.parse_args("")
        assert sid == "10"
        assert limit == 10
        assert name == "最新赛季"
        assert player_names == []

    def test_single_digit_valid_season(self):
        sid, limit, name, player_names = q.parse_args("6")
        assert sid == "6"
        assert limit == 10
        assert name == "6"
        assert player_names == []

    def test_single_digit_min_season(self):
        sid, limit, name, player_names = q.parse_args("1")
        assert sid == "1"
        assert limit == 10

    def test_single_digit_7_valid_season(self):
        sid, limit, name, player_names = q.parse_args("7")
        assert sid == "7"
        assert limit == 10

    def test_single_digit_out_of_range_is_limit(self):
        sid, limit, name, player_names = q.parse_args("100")
        assert sid == "10"
        assert limit == 100
        assert name == "最新赛季"
        assert player_names == []

    def test_single_digit_zero_clamped_to_1(self):
        sid, limit, name, player_names = q.parse_args("0")
        assert limit == 1

    def test_single_alias_zuixin(self):
        sid, limit, name, player_names = q.parse_args("最新")
        assert sid == "10"
        assert limit == 10
        assert name == "最新"
        assert player_names == []

    def test_single_alias_shangsaiji(self):
        sid, limit, name, player_names = q.parse_args("上赛季")
        assert sid == "9"
        assert limit == 10
        assert name == "上赛季"
        assert player_names == []

    def test_single_alias_default(self):
        sid, limit, name, player_names = q.parse_args("默认")
        assert sid == "10"
        assert limit == 10

    def test_single_non_alias_is_player_name(self):
        sid, limit, name, player_names = q.parse_args("小明")
        assert sid == "10"
        assert limit == 10
        assert name == "最新赛季"
        assert player_names == ["小明"]

    def test_season_num_with_limit(self):
        sid, limit, name, player_names = q.parse_args("5 50")
        assert sid == "5"
        assert limit == 50
        assert name == "5"
        assert player_names == []

    def test_season_alias_with_limit(self):
        sid, limit, name, player_names = q.parse_args("最新 100")
        assert sid == "10"
        assert limit == 100
        assert name == "最新"
        assert player_names == []

    def test_season_num_with_player_name(self):
        sid, limit, name, player_names = q.parse_args("6 小明")
        assert sid == "6"
        assert limit == 10
        assert name == "6"
        assert player_names == ["小明"]

    def test_season_alias_with_player_name(self):
        sid, limit, name, player_names = q.parse_args("上赛季 小红")
        assert sid == "9"
        assert limit == 10
        assert name == "上赛季"
        assert player_names == ["小红"]

    def test_invalid_season_text_returns_none(self):
        sid, limit, name, player_names = q.parse_args("invalid 50")
        assert sid is None
        assert name == "INVALID"

    def test_digit_0_as_season_not_valid(self):
        """0 is not a valid season ID for new arena"""
        sid, limit, name, player_names = q.parse_args("0")
        assert sid == "10"
        assert limit == 1  # clamped from 0


class TestParseArgsOld:
    """旧版竞技场 (is_old=True)"""

    def test_empty_input(self):
        sid, limit, name, player_names = q.parse_args("", is_old=True)
        assert sid == "56"
        assert limit == 10
        assert name == "56"
        assert player_names == []

    def test_single_digit_valid_season(self):
        sid, limit, name, player_names = q.parse_args("50", is_old=True)
        assert sid == "50"
        assert limit == 10

    def test_single_digit_min_old_season(self):
        sid, limit, name, player_names = q.parse_args("49", is_old=True)
        assert sid == "49"

    def test_single_digit_out_of_range_is_limit(self):
        sid, limit, name, player_names = q.parse_args("100", is_old=True)
        assert sid == "56"
        assert limit == 100
        assert player_names == []

    def test_single_digit_48_out_of_range_is_limit(self):
        """48 is below old season range, treated as limit"""
        sid, limit, name, player_names = q.parse_args("48", is_old=True)
        assert sid == "56"
        assert limit == 48

    def test_single_alias_zuixin(self):
        sid, limit, name, player_names = q.parse_args("最新", is_old=True)
        assert sid == "56"
        assert name == "最新"

    def test_single_alias_shangsaiji(self):
        sid, limit, name, player_names = q.parse_args("上赛季", is_old=True)
        assert sid == "55"
        assert name == "上赛季"

    def test_single_alias_default(self):
        sid, limit, name, player_names = q.parse_args("默认", is_old=True)
        assert sid == "56"
        assert name == "默认"

    def test_single_non_alias_is_player_name(self):
        sid, limit, name, player_names = q.parse_args("小明", is_old=True)
        assert sid == "56"
        assert limit == 10
        assert name == "56"
        assert player_names == ["小明"]

    def test_season_num_with_player_name(self):
        sid, limit, name, player_names = q.parse_args("50 小明", is_old=True)
        assert sid == "50"
        assert limit == 10
        assert player_names == ["小明"]

    def test_season_alias_with_player_name(self):
        sid, limit, name, player_names = q.parse_args("上赛季 小红", is_old=True)
        assert sid == "55"
        assert player_names == ["小红"]

    def test_max_old_season(self):
        sid, limit, name, player_names = q.parse_args("56", is_old=True)
        assert sid == "56"


class TestParseArgsEdgeCases:
    """边界与组合"""

    def test_player_name_with_spaces(self):
        """名带空格的会被 split 拆开，last non-digit 为名"""
        sid, limit, name, player_names = q.parse_args("6 小明 小红")
        assert sid is None  # "6 小明" is not a valid season key
        assert player_names == ["小红"]

    def test_large_limit(self):
        sid, limit, name, player_names = q.parse_args("最新 999")
        assert limit == 999

    def test_season_by_number_string(self):
        """数字字符串直接作为赛季号"""
        sid, limit, name, player_names = q.parse_args("3 30")
        assert sid == "3"
        assert limit == 30


# ============================================================
# _cache_path
# ============================================================

class TestCachePath:
    def test_new_arena_path(self):
        path = q._cache_path("undergroundarena", "6", 1)
        parts = path.parts
        assert "undergroundarena" in parts
        assert "season_6" in parts
        assert path.name == "page_1.json"

    def test_old_arena_path(self):
        path = q._cache_path("arena", "56", 3)
        assert "arena" in str(path)
        assert "season_56" in str(path)
        assert path.name == "page_3.json"


# ============================================================
# _path_to_cache_key
# ============================================================

class TestPathToCacheKey:
    def test_valid_path(self):
        path = q._cache_path("undergroundarena", "6", 2)
        key = q._path_to_cache_key(path)
        assert key == ("undergroundarena", "6", 2)

    def test_old_arena_path(self):
        path = q._cache_path("arena", "55", 5)
        key = q._path_to_cache_key(path)
        assert key == ("arena", "55", 5)

    def test_invalid_path_returns_none(self):
        path = Path("/tmp/not/a/cache/file.json")
        key = q._path_to_cache_key(path)
        assert key is None

    def test_nested_invalid_path_no_underscore_in_season(self):
        path = Path("/tmp/foo/bar/baz/page_1.json")
        key = q._path_to_cache_key(path)
        assert key is None  # "baz" has no "_" → ValueError → None


# ============================================================
# _find_player_in_page
# ============================================================

class TestFindPlayerInPage:
    def test_finds_player_case_insensitive(self):
        players = [
            {"battle_tag": "小明#1234", "position": 1, "score": 9999},
            {"battle_tag": "小红#5678", "position": 2, "score": 8888},
        ]
        result = q._find_player_in_page(players, "小明")
        assert result is not None
        assert result["battle_tag"] == "小明#1234"

    def test_finds_player_different_case(self):
        players = [{"battle_tag": "PlayerName#1234", "position": 1}]
        result = q._find_player_in_page(players, "playername")
        assert result is not None

    def test_returns_none_when_not_found(self):
        players = [{"battle_tag": "AAA#1111", "position": 1}]
        result = q._find_player_in_page(players, "BBB")
        assert result is None

    def test_handles_missing_battle_tag(self):
        players = [{"position": 1, "score": 100}]
        result = q._find_player_in_page(players, "anything")
        assert result is None

    def test_empty_list(self):
        result = q._find_player_in_page([], "nobody")
        assert result is None

    def test_tag_without_hash(self):
        players = [{"battle_tag": "NoHash", "position": 1}]
        result = q._find_player_in_page(players, "NoHash")
        assert result is not None

    def test_exact_name_match_priority(self):
        """Exact match is preferred over substring match."""
        players = [
            {"battle_tag": "abc#1234", "position": 1},
            {"battle_tag": "abcdef#5678", "position": 2},
        ]
        result = q._find_player_in_page(players, "abc")
        assert result is not None
        assert result["battle_tag"] == "abc#1234"

    def test_substring_match_fallback(self):
        """When no exact match, substring match should work."""
        players = [
            {"battle_tag": "Alice#1111", "position": 1},
            {"battle_tag": "浮生若梦#2222", "position": 2},
        ]
        result = q._find_player_in_page(players, "浮")
        assert result is not None
        assert result["battle_tag"] == "浮生若梦#2222"

    def test_substring_match_exact_not_first(self):
        """Substring match finds the first player whose name contains the query."""
        players = [
            {"battle_tag": "Alice#1111", "position": 1},
            {"battle_tag": "浮生若梦#2222", "position": 2},
            {"battle_tag": "浮云#3333", "position": 3},
        ]
        result = q._find_player_in_page(players, "浮")
        assert result is not None
        assert result["battle_tag"] == "浮生若梦#2222"


# ============================================================
# _find_all_players_in_page
# ============================================================

class TestFindAllPlayersInPage:
    def test_returns_all_substring_matches(self):
        players = [
            {"battle_tag": "敲可爱丨小明#1111", "position": 1, "score": 9000},
            {"battle_tag": "OtherGuy#2222", "position": 2, "score": 8000},
            {"battle_tag": "敲可爱丨小红#3333", "position": 3, "score": 7000},
        ]
        result = q._find_all_players_in_page(players, "敲可爱")
        assert len(result) == 2
        names = {p["battle_tag"].split("#")[0] for p in result}
        assert names == {"敲可爱丨小明", "敲可爱丨小红"}

    def test_case_insensitive(self):
        players = [
            {"battle_tag": "XiaoMing#1111", "position": 1},
            {"battle_tag": "XIAOHONG#2222", "position": 2},
        ]
        result = q._find_all_players_in_page(players, "xiao")
        assert len(result) == 2

    def test_no_matches_returns_empty(self):
        players = [{"battle_tag": "Alice#1111", "position": 1}]
        result = q._find_all_players_in_page(players, "zzz")
        assert result == []

    def test_empty_page(self):
        result = q._find_all_players_in_page([], "anything")
        assert result == []

    def test_missing_battle_tag_skipped(self):
        players = [
            {"position": 1},
            {"battle_tag": "Target#1234", "position": 2},
        ]
        result = q._find_all_players_in_page(players, "Target")
        assert len(result) == 1


# ============================================================
# _search_all_players_in_season
# ============================================================

class TestSearchAllPlayersInSeason:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    @pytest.mark.asyncio
    async def test_finds_all_across_pages(self, monkeypatch):
        """Should collect matching players from all pages without stopping early."""
        async def mock_fetch(client, mode, season_id, page):
            if page == 1:
                return [
                    {"battle_tag": "敲可爱丨小明#1111", "position": 1, "score": 9000},
                    {"battle_tag": "Other#2222", "position": 2, "score": 8000},
                ]
            elif page == 2:
                return [
                    {"battle_tag": "敲可爱丨小红#3333", "position": 30, "score": 7000},
                ]
            return []

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._search_all_players_in_season("undergroundarena", "6", "敲可爱")
        assert len(result) == 2
        names = {p["battle_tag"].split("#")[0] for p in result}
        assert names == {"敲可爱丨小明", "敲可爱丨小红"}

    @pytest.mark.asyncio
    async def test_returns_empty_when_none_found(self, monkeypatch):
        async def mock_fetch(client, mode, season_id, page):
            if page == 1:
                return [{"battle_tag": "Other#1111", "position": 1}]
            return []

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._search_all_players_in_season("arena", "50", "Nobody")
        assert result == []

    @pytest.mark.asyncio
    async def test_stops_on_empty_api_response(self, monkeypatch):
        """When API returns empty, stop scanning further pages."""
        pages_fetched = []

        async def mock_fetch(client, mode, season_id, page):
            pages_fetched.append(page)
            if page == 1:
                return [{"battle_tag": "Test#1111", "position": 1}]
            return []  # page 2 is empty → should break

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        await q._search_all_players_in_season("arena", "50", "Test")
        assert pages_fetched == [1, 2]  # page 1 fetched, page 2 fetched (returned empty → break)


# ============================================================
# _resolve_cache_ttl
# ============================================================

class TestResolveCacheTTL:
    def test_latest_underground_has_ttl(self):
        assert q._resolve_cache_ttl("undergroundarena", "10") == q.CACHE_TTL

    def test_old_underground_no_ttl(self):
        assert q._resolve_cache_ttl("undergroundarena", "9") is None
        assert q._resolve_cache_ttl("undergroundarena", "1") is None

    def test_old_arena_no_ttl(self):
        assert q._resolve_cache_ttl("arena", "56") is None
        assert q._resolve_cache_ttl("arena", "50") is None

    def test_unknown_mode_no_ttl(self):
        assert q._resolve_cache_ttl("unknown", "1") is None


# ============================================================
# _rank_prefix
# ============================================================

class TestRankPrefix:
    def test_top_10(self):
        assert q._rank_prefix(1) == "[第1] "
        assert q._rank_prefix(10) == "[第10] "

    def test_top_25(self):
        assert q._rank_prefix(11) == "[前25] "
        assert q._rank_prefix(25) == "[前25] "

    def test_top_50(self):
        assert q._rank_prefix(26) == "[前50] "
        assert q._rank_prefix(50) == "[前50] "

    def test_top_100(self):
        assert q._rank_prefix(51) == "[前100] "
        assert q._rank_prefix(100) == "[前100] "

    def test_beyond_100(self):
        assert q._rank_prefix(101) == " " * 11

    def test_all_prefixes_end_with_space(self):
        """All rank prefixes should end with a space for formatting consistency."""
        for pos in [1, 11, 26, 51]:
            assert q._rank_prefix(pos).endswith(" "), f"Position {pos} prefix missing trailing space"


# ============================================================
# _should_cache
# ============================================================

class TestShouldCache:
    def test_always_true(self):
        assert q._should_cache("undergroundarena", "6") is True
        assert q._should_cache("undergroundarena", "1") is True
        assert q._should_cache("arena", "56") is True
        assert q._should_cache("unknown", "0") is True


# ============================================================
# _load_cache / _save_cache — 磁盘 + 内存缓存
# ============================================================

class TestLoadSaveCache:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        """Redirect DATA_DIR to a temp dir for isolated testing."""
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        # Clear memory cache between tests
        q._mem_cache.clear()
        yield
        # Cleanup
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    def test_save_and_load(self):
        path = q._cache_path("undergroundarena", "5", 1)
        data = [{"battle_tag": "Test#1234", "position": 1}]
        q._save_cache(path, data)

        loaded = q._load_cache(path)
        assert loaded == data

    def test_load_nonexistent(self):
        path = q._cache_path("undergroundarena", "1", 99)
        result = q._load_cache(path)
        assert result is None

    def test_ttl_expired_returns_none(self, monkeypatch):
        path = q._cache_path("undergroundarena", "6", 1)
        data = [{"battle_tag": "Test#1234"}]
        q._save_cache(path, data)

        # Advance time past TTL
        future = time.time() + q.CACHE_TTL + 10
        monkeypatch.setattr(time, "time", lambda: future)

        loaded = q._load_cache(path, ttl=q.CACHE_TTL)
        assert loaded is None

    def test_ttl_none_always_loads(self):
        path = q._cache_path("arena", "55", 1)
        data = [{"battle_tag": "Old#1234"}]
        q._save_cache(path, data)

        # Set file mtime far in the past
        past = time.time() - 100000
        path.touch()
        import os
        os.utime(str(path), (past, past))

        loaded = q._load_cache(path, ttl=None)
        assert loaded == data

    def test_memory_cache_hit(self):
        path = q._cache_path("undergroundarena", "5", 1)
        data = [{"battle_tag": "Mem#1234"}]
        q._save_cache(path, data)

        # Delete disk cache to prove memory hit
        path.unlink()

        loaded = q._load_cache(path)
        assert loaded == data

    def test_memory_cache_expiry_for_ttl_season(self, monkeypatch):
        path = q._cache_path("undergroundarena", "6", 1)
        data = [{"battle_tag": "Expire#1234"}]
        q._save_cache(path, data)

        # Advance time past TTL
        future = time.time() + q.CACHE_TTL + 10
        monkeypatch.setattr(time, "time", lambda: future)

        # Memory cache should be expired, disk check will be done
        # File exists but TTL expired -> returns None
        loaded = q._load_cache(path, ttl=q.CACHE_TTL)
        assert loaded is None

    def test_memory_cache_permanent_for_no_ttl(self, monkeypatch):
        path = q._cache_path("arena", "50", 1)
        data = [{"battle_tag": "Perm#1234"}]
        q._save_cache(path, data)

        # Delete disk to force memory-only
        path.unlink()

        # Advance time past CACHE_TTL
        future = time.time() + q.CACHE_TTL * 10
        monkeypatch.setattr(time, "time", lambda: future)

        # ttl=None means permanent, memory cache should still hit
        loaded = q._load_cache(path, ttl=None)
        assert loaded == data

    def test_corrupt_json_returns_none(self):
        path = q._cache_path("undergroundarena", "1", 1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid json", encoding="utf-8")

        result = q._load_cache(path)
        assert result is None


# ============================================================
# _save_season_total / _load_season_total
# ============================================================

class TestSeasonTotal:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_roundtrip(self):
        assert q._load_season_total("undergroundarena", "7") is None
        q._save_season_total("undergroundarena", "7", 500)
        assert q._load_season_total("undergroundarena", "7") == 500

    def test_load_missing_returns_none(self):
        assert q._load_season_total("undergroundarena", "7") is None

    def test_corrupt_returns_none(self):
        path = q._season_total_path("undergroundarena", "7")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid json", encoding="utf-8")
        assert q._load_season_total("undergroundarena", "7") is None

    def test_zero_total_returns_none(self):
        q._save_season_total("undergroundarena", "7", 0)
        assert q._load_season_total("undergroundarena", "7") is None


# ============================================================
# _fetch_all_pages — async
# ============================================================

class TestFetchAllPages:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    @pytest.mark.asyncio
    async def test_all_cached_no_api_calls(self, monkeypatch):
        """When all pages are cached, API should not be called."""
        for page in range(1, 3):
            path = q._cache_path("arena", "50", page)
            q._save_cache(path, [{"battle_tag": f"Player{page}#1234", "position": page}])

        # Patch _fetch_page_from_api to ensure it's not called
        mock_fetch = AsyncMock()
        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._fetch_all_pages("arena", "50", 2, use_cache=True)
        assert len(result) == 2
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_mixed_cache_and_api(self, monkeypatch):
        """Page 1 cached, page 2 fetched from API."""
        q._save_cache(
            q._cache_path("arena", "50", 1),
            [{"battle_tag": "Cached#1234", "position": 1}],
        )

        async def mock_fetch(client, mode, season_id, page):
            return [{"battle_tag": f"Fetched{page}#1234", "position": page}]

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._fetch_all_pages("arena", "50", 2, use_cache=True)
        assert len(result) == 2
        tags = [p["battle_tag"] for p in result]
        assert "Cached#1234" in tags
        assert "Fetched2#1234" in tags

    @pytest.mark.asyncio
    async def test_no_cache_uses_api_for_all(self, monkeypatch):
        call_count = 0

        async def mock_fetch(client, mode, season_id, page):
            nonlocal call_count
            call_count += 1
            return [{"battle_tag": f"API{page}#1234", "position": page}]

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._fetch_all_pages("arena", "50", 2, use_cache=False)
        assert call_count == 2
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_ttl_expired_refetches(self, monkeypatch):
        """Cached page with expired TTL should be refetched."""
        path = q._cache_path("undergroundarena", "6", 1)
        q._save_cache(path, [{"battle_tag": "Stale#1234", "position": 1}])

        api_called = False

        async def mock_fetch(client, mode, season_id, page):
            nonlocal api_called
            api_called = True
            return [{"battle_tag": "Fresh#1234", "position": 1}]

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)
        # Override _load_cache to simulate TTL expiry on this specific call
        original_load = q._load_cache

        def mock_load(p, ttl=None):
            if p == path:
                return None  # Simulate TTL expired
            return original_load(p, ttl)

        monkeypatch.setattr(q, "_load_cache", mock_load)

        result = await q._fetch_all_pages("undergroundarena", "6", 1, use_cache=True, ttl=3600)
        assert api_called
        assert result[0]["battle_tag"] == "Fresh#1234"

    @pytest.mark.asyncio
    async def test_past_season_incomplete_cache_refetches(self, monkeypatch):
        """A past season cached mid-season (fewer players than total) is fully refetched."""
        q._save_season_total("undergroundarena", "7", 500)
        # Only page 1 cached, with a mere 2 players (the stale state).
        q._save_cache(
            q._cache_path("undergroundarena", "7", 1),
            [{"battle_tag": "A#1", "position": 1}, {"battle_tag": "B#2", "position": 2}],
        )

        refreshed = [{"battle_tag": f"P{i}#1", "position": i} for i in range(1, 26)]
        mock_refresh = AsyncMock(return_value=refreshed)
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)

        result = await q._fetch_all_pages("undergroundarena", "7", 1, use_cache=True)
        mock_refresh.assert_awaited_once()
        assert len(result) == 25

    @pytest.mark.asyncio
    async def test_past_season_complete_cache_no_refetch(self, monkeypatch):
        """A complete past-season cache is served as-is without any API calls."""
        q._save_season_total("undergroundarena", "7", 50)
        for page in range(1, 3):
            q._save_cache(
                q._cache_path("undergroundarena", "7", page),
                [{"battle_tag": f"P{page * 25 + i}#1", "position": page * 25 + i} for i in range(25)],
            )

        mock_refresh = AsyncMock()
        mock_fetch = AsyncMock()
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)
        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._fetch_all_pages("undergroundarena", "7", 2, use_cache=True)
        mock_refresh.assert_not_called()
        mock_fetch.assert_not_called()
        assert len(result) == 50

    @pytest.mark.asyncio
    async def test_past_season_without_total_falls_back(self, monkeypatch):
        """Without a recorded total, past-season queries keep the legacy behaviour."""
        q._save_cache(
            q._cache_path("arena", "50", 1),
            [{"battle_tag": "Cached#1", "position": 1}],
        )
        mock_refresh = AsyncMock()
        mock_fetch = AsyncMock()
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)
        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._fetch_all_pages("arena", "50", 1, use_cache=True)
        mock_refresh.assert_not_called()
        assert len(result) == 1
        assert result[0]["battle_tag"] == "Cached#1"


# ============================================================
# _search_player_in_season — async
# ============================================================

class TestSearchPlayerInSeason:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    @pytest.mark.asyncio
    async def test_finds_player_in_first_page_cache(self):
        q._save_cache(
            q._cache_path("arena", "50", 1),
            [{"battle_tag": "Target#1234", "position": 5, "score": 9000}],
        )

        result = await q._search_player_in_season("arena", "50", "Target")
        assert result is not None
        assert result["position"] == 5
        assert result["score"] == 9000

    @pytest.mark.asyncio
    async def test_finds_player_in_later_page_via_api(self, monkeypatch):
        page2 = None

        async def mock_fetch(client, mode, season_id, page):
            nonlocal page2
            if page == 1:
                return [{"battle_tag": "Other#1234", "position": 1}]
            elif page == 2:
                page2 = [{"battle_tag": "Target#5678", "position": 30, "score": 7000}]
                return page2
            return []

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._search_player_in_season("undergroundarena", "6", "Target")
        assert result is not None
        assert result["position"] == 30

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self, monkeypatch):
        async def mock_fetch(client, mode, season_id, page):
            return [] if page > 1 else [{"battle_tag": "Other#1234", "position": 1}]

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._search_player_in_season("arena", "50", "Nobody")
        assert result is None

    @pytest.mark.asyncio
    async def test_stops_early_on_match(self, monkeypatch):
        """Should stop fetching after finding the player."""
        pages_fetched = []

        async def mock_fetch(client, mode, season_id, page):
            pages_fetched.append(page)
            if page == 1:
                return [{"battle_tag": "Hit#1234", "position": 1}]
            return [{"battle_tag": f"Extra{page}#1234", "position": page}]

        monkeypatch.setattr(q, "_fetch_page_from_api", mock_fetch)

        result = await q._search_player_in_season("arena", "50", "Hit")
        assert result is not None
        assert pages_fetched == [1]  # Only page 1 was fetched


# ============================================================
# _get_cached_season_all — async
# ============================================================

class TestGetCachedSeasonAll:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    @pytest.mark.asyncio
    async def test_empty_dir(self):
        result = await q._get_cached_season_all("undergroundarena", "1")
        assert result == []

    @pytest.mark.asyncio
    async def test_loads_all_pages(self):
        for page in range(1, 4):
            q._save_cache(
                q._cache_path("arena", "55", page),
                [{"battle_tag": f"P{page}#1234", "position": page}],
            )

        result = await q._get_cached_season_all("arena", "55")
        assert len(result) == 3

    @pytest.mark.asyncio
    async def test_pages_sorted(self):
        q._save_cache(q._cache_path("arena", "55", 2), [{"battle_tag": "P2#1234", "position": 2}])
        q._save_cache(q._cache_path("arena", "55", 1), [{"battle_tag": "P1#1234", "position": 1}])

        result = await q._get_cached_season_all("arena", "55")
        assert result[0]["position"] == 1
        assert result[1]["position"] == 2


# ============================================================
# _ensure_season_complete / _fetch_season_total — async
# ============================================================

class TestEnsureSeasonComplete:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()

    @pytest.mark.asyncio
    async def test_past_season_no_total_backfills(self, monkeypatch):
        """No recorded total + empty cache → discover total then full refresh."""
        async def fake_total(mode, sid):
            return 500

        refreshed = [{"battle_tag": f"P{i}#1", "position": i} for i in range(1, 501)]
        mock_refresh = AsyncMock(return_value=refreshed)
        monkeypatch.setattr(q, "_fetch_season_total", fake_total)
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)

        result = await q._ensure_season_complete("undergroundarena", "7")
        mock_refresh.assert_awaited_once()
        assert len(result) == 500

    @pytest.mark.asyncio
    async def test_past_season_complete_returns_cache(self, monkeypatch):
        """Complete finalized cache → returned as-is, no API calls."""
        q._save_season_total("undergroundarena", "7", 50)
        for page in range(1, 3):
            q._save_cache(
                q._cache_path("undergroundarena", "7", page),
                [{"battle_tag": f"P{page * 25 + i}#1", "position": page * 25 + i} for i in range(25)],
            )
        mock_refresh = AsyncMock()
        mock_total = AsyncMock()
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)
        monkeypatch.setattr(q, "_fetch_season_total", mock_total)

        result = await q._ensure_season_complete("undergroundarena", "7")
        mock_refresh.assert_not_called()
        mock_total.assert_not_called()
        assert len(result) == 50

    @pytest.mark.asyncio
    async def test_past_season_incomplete_refreshes(self, monkeypatch):
        """Recorded total larger than cache → full refresh."""
        q._save_season_total("undergroundarena", "7", 500)
        q._save_cache(
            q._cache_path("undergroundarena", "7", 1),
            [{"battle_tag": "A#1", "position": 1}, {"battle_tag": "B#2", "position": 2}],
        )
        refreshed = [{"battle_tag": f"P{i}#1", "position": i} for i in range(1, 501)]
        mock_refresh = AsyncMock(return_value=refreshed)
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)

        result = await q._ensure_season_complete("undergroundarena", "7")
        mock_refresh.assert_awaited_once()
        assert len(result) == 500

    @pytest.mark.asyncio
    async def test_latest_season_uses_ttl_fetch(self, monkeypatch):
        """The live season is fetched TTL-aware and never backfilled/frozen."""
        mock_refresh = AsyncMock()
        mock_fetch_all = AsyncMock(return_value=[{"battle_tag": "Live#1", "position": 1}])
        monkeypatch.setattr(q, "_refresh_full_season", mock_refresh)
        monkeypatch.setattr(q, "_fetch_all_pages", mock_fetch_all)

        await q._ensure_season_complete("undergroundarena", q.SEASON_ALIASES["默认"])
        mock_refresh.assert_not_called()
        mock_fetch_all.assert_awaited_once()


# ============================================================
# SEASON_ALIASES / OLD_SEASON_ALIASES
# ============================================================

class TestSeasonAliases:
    def test_new_season_aliases(self):
        assert q.SEASON_ALIASES["最新"] == "10"
        assert q.SEASON_ALIASES["上赛季"] == "9"
        assert q.SEASON_ALIASES["默认"] == "10"

    def test_old_season_aliases(self):
        assert q.OLD_SEASON_ALIASES["最新"] == "56"
        assert q.OLD_SEASON_ALIASES["上赛季"] == "55"
        assert q.OLD_SEASON_ALIASES["默认"] == "56"

    def test_all_new_seasons(self):
        assert q.ALL_NEW_SEASONS == [str(i) for i in range(1, 11)]
        assert len(q.ALL_NEW_SEASONS) == 10

    def test_all_old_seasons(self):
        assert q.ALL_OLD_SEASONS == [str(i) for i in range(49, 57)]
        assert len(q.ALL_OLD_SEASONS) == 8


# ============================================================
# _comma_split
# ============================================================

class TestCommaSplit:
    def test_none(self):
        assert q._comma_split(None) == []

    def test_empty_string(self):
        assert q._comma_split("") == []

    def test_single_name(self):
        assert q._comma_split("小明") == ["小明"]

    def test_comma_separated_english(self):
        assert q._comma_split("Alice,Bob") == ["Alice", "Bob"]

    def test_chinese_comma(self):
        assert q._comma_split("小明，小红") == ["小明", "小红"]

    def test_mixed_commas(self):
        assert q._comma_split("Alice,小红，Charlie") == ["Alice", "小红", "Charlie"]

    def test_strips_whitespace(self):
        assert q._comma_split(" 小明 , 小红 ") == ["小明", "小红"]

    def test_filters_empty_tokens(self):
        assert q._comma_split("小明,,小红") == ["小明", "小红"]


# ============================================================
# parse_args — 逗号多玩家
# ============================================================

class TestParseArgsCommaSeparated:
    """Comma-separated player names for multi-ID queries."""

    def test_single_player_comma_noop(self):
        """A single name with no comma returns a one-element list."""
        _, _, _, player_names = q.parse_args("小明")
        assert player_names == ["小明"]

    def test_two_players_english_comma(self):
        _, _, _, player_names = q.parse_args("Alice,Bob")
        assert player_names == ["Alice", "Bob"]

    def test_two_players_chinese_comma(self):
        _, _, _, player_names = q.parse_args("小明，小红")
        assert player_names == ["小明", "小红"]

    def test_mixed_comma(self):
        _, _, _, player_names = q.parse_args("Alice,小红，Charlie")
        assert player_names == ["Alice", "小红", "Charlie"]

    def test_with_season_and_comma(self):
        sid, limit, name, player_names = q.parse_args("6 小明,小红")
        assert sid == "6"
        assert limit == 10
        assert player_names == ["小明", "小红"]

    def test_with_season_limit_and_comma(self):
        """With season, limit, and comma players the limit is the last digit before players."""
        pass  # This pattern is not supported — last digit is always limit

    def test_comma_players_no_spaces_around_comma(self):
        """Multi-player comma separation: no spaces around commas (space-splitting comes first)."""
        _, _, _, player_names = q.parse_args("小明,小红")
        assert player_names == ["小明", "小红"]

    def test_old_arena_comma_players(self):
        sid, limit, name, player_names = q.parse_args("50 Alice,Bob", is_old=True)
        assert sid == "50"
        assert player_names == ["Alice", "Bob"]


# ============================================================
# _resolve_rank_player_input
# ============================================================

class TestResolveRankPlayerInput:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        # Clear any cached bindings in the bind_account module
        import arena_bot_cn.plugins.bind_account as b
        b._bindings_cache = None
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        b._bindings_cache = None

    def _setup_bindings(self):
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "xiaoming": {"qq": "111", "name": "XiaoMing"},
                "xiaohong": {"qq": "111", "name": "XiaoHong"},
                "progamer2024": {"qq": "111", "name": "ProGamer2024"},
            }
        })

    def test_exact_match_own_binding(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("XiaoMing", "111")
        assert ids == ["XiaoMing"]
        assert from_binding is True

    def test_exact_match_case_insensitive(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("xiaoming", "111")
        assert ids == ["XiaoMing"]
        assert from_binding is True

    def test_exact_match_someone_elses_binding_falls_back(self):
        """If the exact match belongs to a different QQ, fall back to raw token."""
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "xiaoming": {"qq": "999", "name": "XiaoMing"},
            }
        })
        ids, from_binding = q._resolve_rank_player_input("XiaoMing", "111")
        # Belongs to QQ 999, so should fall back to raw
        assert ids == ["XiaoMing"]
        assert from_binding is False

    def test_fuzzy_substring_match(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("Xiao", "111")
        assert "XiaoMing" in ids
        assert "XiaoHong" in ids
        assert len(ids) == 2
        assert from_binding is True

    def test_fuzzy_single_match(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("Ming", "111")
        assert ids == ["XiaoMing"]
        assert from_binding is True

    def test_fuzzy_match_deduplicates_by_display_name(self):
        """If bindings have duplicate display names, deduplicate."""
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "player1": {"qq": "111", "name": "SameName"},
                "player2": {"qq": "111", "name": "SameName"},
            }
        })
        ids, from_binding = q._resolve_rank_player_input("player", "111")
        assert ids == ["SameName"]
        assert from_binding is True

    def test_no_match_falls_back_to_raw(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("Stranger", "111")
        assert ids == ["Stranger"]
        assert from_binding is False

    def test_empty_token(self):
        self._setup_bindings()
        ids, from_binding = q._resolve_rank_player_input("   ", "111")
        assert ids == []
        assert from_binding is False

    def test_no_bindings_for_qq(self):
        self._setup_bindings()
        # QQ 222 has no bindings
        ids, from_binding = q._resolve_rank_player_input("Xiao", "222")
        assert ids == ["Xiao"]
        assert from_binding is False


# ============================================================
# query_arena — 多玩家
# ============================================================

class TestQueryArenaMultiPlayer:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._mem_cache.clear()
        import arena_bot_cn.plugins.bind_account as b
        b._bindings_cache = None
        monkeypatch.setattr(b, "DATA_DIR", self.tmpdir)
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._mem_cache.clear()
        b._bindings_cache = None
        b._save_bindings({"by_game_id": {}})

    @pytest.mark.asyncio
    async def test_multi_player_combined_output(self, monkeypatch):
        """Multiple exact-match players should all appear in output."""
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "alice": {"qq": "111", "name": "Alice"},
                "bob": {"qq": "111", "name": "Bob"},
            }
        })

        async def mock_search(mode, season_id, player_name):
            if player_name == "Alice":
                return {"battle_tag": "Alice#1234", "position": 5, "score": 9000}
            if player_name == "Bob":
                return {"battle_tag": "Bob#5678", "position": 12, "score": 8500}
            return None

        monkeypatch.setattr(q, "_search_player_in_season", mock_search)

        matcher = AsyncMock()
        await q.query_arena(matcher, "undergroundarena", "6", 10, "6", ["Alice", "Bob"], "111")
        reply = matcher.finish.call_args[0][0]
        assert "Alice" in reply
        assert "Bob" in reply

    @pytest.mark.asyncio
    async def test_multi_player_partial_failure(self, monkeypatch):
        """Not-found players should be listed at the end. Raw fallback → find-all."""
        async def mock_find_all(mode, season_id, player_name):
            if player_name == "Alice":
                return [{"battle_tag": "Alice#1234", "position": 5, "score": 9000}]
            return []

        monkeypatch.setattr(q, "_search_all_players_in_season", mock_find_all)

        matcher = AsyncMock()
        await q.query_arena(matcher, "arena", "50", 10, "50", ["Alice", "Nobody"], "111")
        reply = matcher.finish.call_args[0][0]
        assert "Alice" in reply
        assert "未找到【Nobody】" in reply

    @pytest.mark.asyncio
    async def test_multi_player_all_failure(self, monkeypatch):
        """All not found should show all errors. Raw fallback → find-all."""
        async def mock_find_all(mode, season_id, player_name):
            return []

        monkeypatch.setattr(q, "_search_all_players_in_season", mock_find_all)

        matcher = AsyncMock()
        await q.query_arena(matcher, "arena", "50", 10, "50", ["A", "B"], "111")
        reply = matcher.finish.call_args[0][0]
        assert "未找到【A】" in reply
        assert "未找到【B】" in reply

    @pytest.mark.asyncio
    async def test_single_player_still_works(self, monkeypatch):
        """Single binding-resolved player should use compact format (no --- separator)."""
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "alice": {"qq": "111", "name": "Alice"},
            }
        })

        async def mock_search(mode, season_id, player_name):
            return {"battle_tag": "Alice#1234", "position": 5, "score": 9000}

        monkeypatch.setattr(q, "_search_player_in_season", mock_search)

        matcher = AsyncMock()
        await q.query_arena(matcher, "undergroundarena", "6", 10, "6", ["Alice"], "111")
        reply = matcher.finish.call_args[0][0]
        assert "---" not in reply
        assert "Alice" in reply

    @pytest.mark.asyncio
    async def test_fuzzy_multi_match_searches_all(self, monkeypatch):
        """A fuzzy token matching multiple bindings should use find-all with the original token."""
        import arena_bot_cn.plugins.bind_account as b
        b._save_bindings({
            "by_game_id": {
                "xiaoming": {"qq": "111", "name": "XiaoMing"},
                "xiaohong": {"qq": "111", "name": "XiaoHong"},
            }
        })

        searched = []

        async def mock_find_all(mode, season_id, player_name):
            searched.append(player_name)
            return [
                {"battle_tag": "XiaoMing#1234", "position": 1, "score": 1000},
                {"battle_tag": "XiaoHong#5678", "position": 2, "score": 900},
            ]

        monkeypatch.setattr(q, "_search_all_players_in_season", mock_find_all)

        matcher = AsyncMock()
        await q.query_arena(matcher, "undergroundarena", "6", 10, "6", ["Xiao"], "111")
        # Fuzzy match → original token "Xiao" used for find-all
        assert searched == ["Xiao"]
        reply = matcher.finish.call_args[0][0]
        assert "XiaoMing" in reply
        assert "XiaoHong" in reply

    @pytest.mark.asyncio
    async def test_no_player_shows_leaderboard(self, monkeypatch):
        """Empty player_names should show the top-N leaderboard."""
        async def mock_fetch_all(mode, season_id, pages_needed, use_cache, ttl):
            return [{"battle_tag": f"P{i}#1234", "position": i, "score": i * 100} for i in range(1, 11)]

        monkeypatch.setattr(q, "_fetch_all_pages", mock_fetch_all)

        matcher = AsyncMock()
        await q.query_arena(matcher, "undergroundarena", "6", 10, "6", [], "111")
        reply = matcher.finish.call_args[0][0]
        assert "P1" in reply


# ============================================================
# 生涯 — 前100名次达成统计
# ============================================================

class TestCareerStats:
    def test_example_from_spec(self):
        records = [
            {"position": 10},
            {"position": 25},
            {"position": 50},
            {"position": 100},
        ]
        lines = q._career_stats_lines(records)
        assert lines == [
            "⭐ 第10名：1次",
            "🔥 第11-25名：1次",
            "💪 第26-50名：1次",
            "🌱 第51-100名：1次",
        ]

    def test_top10_individual_ranks(self):
        records = [{"position": 1}, {"position": 1}, {"position": 3}, {"position": 10}]
        lines = q._career_stats_lines(records)
        assert lines == [
            "🏆 第1名：2次",
            "🥉 第3名：1次",
            "⭐ 第10名：1次",
        ]

    def test_range_boundaries(self):
        records = [{"position": p} for p in (11, 25, 26, 50, 51, 100)]
        lines = q._career_stats_lines(records)
        assert lines == [
            "🔥 第11-25名：2次",
            "💪 第26-50名：2次",
            "🌱 第51-100名：2次",
        ]

    def test_outside_top100_ignored(self):
        records = [{"position": 101}, {"position": 500}, {"position": 0}]
        assert q._career_stats_lines(records) == []

    def test_empty(self):
        assert q._career_stats_lines([]) == []


class TestQueryCareerStats:
    @pytest.mark.asyncio
    async def test_career_appends_stats_section(self):
        async def fake_get(mode, sid):
            if mode == "undergroundarena" and sid == "3":
                return [{"battle_tag": "Alice#1234", "position": 10, "score": 1000}]
            if mode == "undergroundarena" and sid == "4":
                return [{"battle_tag": "Alice#1234", "position": 25, "score": 900}]
            return []

        matcher = AsyncMock()
        with patch.object(q, "_ensure_season_complete", side_effect=fake_get):
            await q.query_career(matcher, "Alice")

        reply = matcher.finish.call_args[0][0]
        assert "【名次统计】" in reply
        assert "⭐ 第10名：1次" in reply
        assert "🔥 第11-25名：1次" in reply

    @pytest.mark.asyncio
    async def test_career_without_top100_stats(self):
        async def fake_get(mode, sid):
            if mode == "undergroundarena" and sid == "2":
                return [{"battle_tag": "Bob#1234", "position": 150, "score": 800}]
            return []

        matcher = AsyncMock()
        with patch.object(q, "_ensure_season_complete", side_effect=fake_get):
            await q.query_career(matcher, "Bob")

        reply = matcher.finish.call_args[0][0]
        assert "暂无前100名记录" in reply


# ============================================================
# Tutorial text — keep the help in sync with the commands
# ============================================================

class TestCutoffSnapshots:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._cutoff_history_cache = None
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._cutoff_history_cache = None

    def _scores(self):
        return {"10": 9000, "25": 8500, "50": 8000, "100": 7500, "500": 6000}

    def test_extract_cutoff_scores(self):
        players = [{"score": 10000 - i} for i in range(600)]
        scores = q._extract_cutoff_scores(players)
        assert scores == {
            "10": 9991, "25": 9976, "50": 9951, "100": 9901, "500": 9501,
        }

    def test_extract_short_list_skips_missing_ranks(self):
        players = [{"score": 100 - i} for i in range(30)]
        scores = q._extract_cutoff_scores(players)
        assert set(scores) == {"10", "25"}
        assert scores["25"] == 76

    def test_record_and_persist(self):
        assert q._record_cutoff_snapshot("undergroundarena", "10", self._scores(), now=1_700_000_000)
        data = q._load_cutoff_history()
        entries = data["undergroundarena"]["10"]
        assert len(entries) == 1
        assert entries[0]["scores"]["10"] == 9000

        q._cutoff_history_cache = None
        assert q._load_cutoff_history()["undergroundarena"]["10"][0]["scores"]["500"] == 6000

    def test_skips_snapshot_within_interval(self):
        now = 1_700_000_000
        assert q._record_cutoff_snapshot("undergroundarena", "10", self._scores(), now=now)
        assert not q._record_cutoff_snapshot("undergroundarena", "10", self._scores(), now=now + 60)
        assert q._record_cutoff_snapshot(
            "undergroundarena", "10", self._scores(), now=now + q.CUTOFF_SNAPSHOT_INTERVAL
        )
        assert len(q._load_cutoff_history()["undergroundarena"]["10"]) == 2

    def test_skips_finalized_season(self):
        assert not q._record_cutoff_snapshot("undergroundarena", "9", self._scores(), now=1_700_000_000)
        assert q._load_cutoff_history() == {}

    def test_caps_history(self, monkeypatch):
        monkeypatch.setattr(q, "MAX_CUTOFF_SNAPSHOTS", 3)
        for i in range(5):
            assert q._record_cutoff_snapshot(
                "undergroundarena", "10", {"10": 9000 + i},
                now=1_700_000_000 + i * q.CUTOFF_SNAPSHOT_INTERVAL,
            )
        entries = q._load_cutoff_history()["undergroundarena"]["10"]
        assert len(entries) == 3
        # 最早的快照作为赛季锚点保留，其余只留最近窗口
        assert [e["scores"]["10"] for e in entries] == [9000, 9003, 9004]

    def test_corrupt_file_returns_empty(self):
        (self.tmpdir / q.CUTOFF_HISTORY_FILENAME).write_text("{bad", encoding="utf-8")
        q._cutoff_history_cache = None
        assert q._load_cutoff_history() == {}

    def test_records_shanghai_wall_time(self):
        assert q._record_cutoff_snapshot(
            "undergroundarena", "10", {"10": 9000}, now=0
        )
        ts = q._load_cutoff_history()["undergroundarena"]["10"][0]["ts"]
        assert ts == "1970-01-01 08:00:00"

    def test_force_replaces_snapshot_in_same_hour(self):
        now = 1_700_000_000
        assert q._record_cutoff_snapshot("undergroundarena", "10", {"10": 9000}, now=now)
        assert q._record_cutoff_snapshot(
            "undergroundarena", "10", {"10": 9010}, now=now + 60, force=True
        )
        entries = q._load_cutoff_history()["undergroundarena"]["10"]
        assert len(entries) == 1
        assert entries[0]["scores"]["10"] == 9010

    def test_force_appends_across_hours(self):
        now = 1_700_000_000
        assert q._record_cutoff_snapshot("undergroundarena", "10", {"10": 9000}, now=now)
        assert q._record_cutoff_snapshot(
            "undergroundarena", "10", {"10": 9010}, now=now + 3600, force=True
        )
        assert len(q._load_cutoff_history()["undergroundarena"]["10"]) == 2


class TestHandleCutoff:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._cutoff_history_cache = None
        self.matcher = AsyncMock()
        self.monkeypatch = monkeypatch
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._cutoff_history_cache = None

    def _players(self):
        return [{"battle_tag": f"P{i}#1", "score": 10000 - i} for i in range(600)]

    async def _call(self, user_input):
        async def fake_fetch(*args, **kwargs):
            return self._players()

        self.monkeypatch.setattr(q, "_fetch_all_pages", fake_fetch)
        self.monkeypatch.setattr(q.cutoff_cmd, "finish", self.matcher.finish)
        args = MagicMock()
        args.extract_plain_text.return_value = user_input
        await q.handle_cutoff(MagicMock(), args)

    @pytest.mark.asyncio
    async def test_records_snapshot_and_replies(self):
        await self._call("10")
        entries = q._load_cutoff_history()["undergroundarena"]["10"]
        assert len(entries) == 1
        assert entries[0]["scores"]["10"] == 9991
        reply = self.matcher.finish.call_args[0][0]
        assert "分数线" in reply
        assert "第10名" in reply

    @pytest.mark.asyncio
    async def test_accepts_new_seasons(self):
        await self._call("8")
        reply = self.matcher.finish.call_args[0][0]
        assert "第8赛季" in reply

    @pytest.mark.asyncio
    async def test_snapshot_failure_does_not_break_reply(self):
        def boom(*args, **kwargs):
            raise RuntimeError("disk full")

        self.monkeypatch.setattr(q, "_record_cutoff_snapshot", boom)
        await self._call("10")
        assert "第10名" in self.matcher.finish.call_args[0][0]


class TestRefreshCutoffSnapshot:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._cutoff_history_cache = None
        self.monkeypatch = monkeypatch
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._cutoff_history_cache = None

    def _players(self):
        return [{"battle_tag": f"P{i}#1", "score": 10000 - i} for i in range(600)]

    def _seed(self, ts):
        q._cutoff_history_cache = {
            "undergroundarena": {
                "10": [{"ts": ts, "scores": {"10": 9000}}],
            }
        }

    @pytest.mark.asyncio
    async def test_skips_fetch_when_latest_snapshot_is_fresh(self):
        self._seed(datetime.now(q.CUTOFF_TZ).strftime("%Y-%m-%d %H:%M:%S"))
        fetch = AsyncMock(return_value=self._players())
        self.monkeypatch.setattr(q, "_fetch_all_pages", fetch)

        assert await q._refresh_latest_cutoff_snapshot() is True
        fetch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fetches_and_records_without_history(self):
        fetch = AsyncMock(return_value=self._players())
        self.monkeypatch.setattr(q, "_fetch_all_pages", fetch)

        assert await q._refresh_latest_cutoff_snapshot() is True
        fetch.assert_awaited()
        history = q._load_cutoff_history()["undergroundarena"]["10"]
        assert len(history) == 1
        assert history[0]["scores"]["10"] == 9991

    @pytest.mark.asyncio
    async def test_fetches_when_snapshot_is_stale(self):
        self._seed("2020-01-01 00:00:00")
        self.monkeypatch.setattr(q, "_fetch_all_pages", AsyncMock(return_value=self._players()))

        assert await q._refresh_latest_cutoff_snapshot() is True
        assert len(q._load_cutoff_history()["undergroundarena"]["10"]) == 2

    @pytest.mark.asyncio
    async def test_force_refresh_bypasses_fresh_skip(self):
        self._seed(datetime.now(q.CUTOFF_TZ).strftime("%Y-%m-%d %H:%M:%S"))
        fetch = AsyncMock(return_value=self._players())
        self.monkeypatch.setattr(q, "_fetch_all_pages", fetch)

        assert await q._refresh_latest_cutoff_snapshot(force=True) is True
        fetch.assert_awaited()
        entries = q._load_cutoff_history()["undergroundarena"]["10"]
        assert len(entries) == 1  # 同一小时被新数据覆盖
        assert entries[0]["scores"]["10"] == 9991

    @pytest.mark.asyncio
    async def test_hourly_job_forces_refresh(self):
        refresh = AsyncMock(return_value=True)
        self.monkeypatch.setattr(q, "_refresh_latest_cutoff_snapshot", refresh)

        await q._hourly_cutoff_snapshot()
        refresh.assert_awaited_once_with(force=True)

    @pytest.mark.asyncio
    async def test_fetch_failure_returns_false(self):
        async def boom(*args, **kwargs):
            raise RuntimeError("network down")

        self.monkeypatch.setattr(q, "_fetch_all_pages", boom)
        assert await q._refresh_latest_cutoff_snapshot() is False

    @pytest.mark.asyncio
    async def test_record_failure_returns_false(self):
        self.monkeypatch.setattr(q, "_fetch_all_pages", AsyncMock(return_value=self._players()))

        def bad_record(*args, **kwargs):
            raise RuntimeError("disk full")

        self.monkeypatch.setattr(q, "_record_cutoff_snapshot", bad_record)
        assert await q._refresh_latest_cutoff_snapshot() is False


class TestCutoffTrend:
    @pytest.fixture(autouse=True)
    def setup(self, monkeypatch):
        self.tmpdir = Path(tempfile.mkdtemp())
        monkeypatch.setattr(q, "DATA_DIR", self.tmpdir)
        q._cutoff_history_cache = None
        self.matcher = AsyncMock()
        self.monkeypatch = monkeypatch
        self.refresh = AsyncMock(return_value=True)
        monkeypatch.setattr(q, "_refresh_latest_cutoff_snapshot", self.refresh)
        yield
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        q._cutoff_history_cache = None

    def _seed(self, season="10", entries=None):
        q._cutoff_history_cache = {
            "undergroundarena": {
                season: entries if entries is not None else [
                    {"ts": "2026-12-01 12:00:00", "scores": {"10": 9000, "25": 8500, "50": 8000}},
                    {"ts": "2026-12-02 12:00:00", "scores": {"10": 9050, "25": 8500, "50": 7950}},
                    {"ts": "2026-12-03 12:00:00", "scores": {"10": 9100, "25": 8400, "50": 7900}},
                ],
            }
        }

    @pytest.mark.asyncio
    async def test_no_snapshots(self):
        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "还没有" in reply
        assert "分数线" in reply
        self.refresh.assert_awaited()

    @pytest.mark.asyncio
    async def test_refresh_failure_without_history(self):
        self.refresh.return_value = False
        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "抓取失败" in reply

    @pytest.mark.asyncio
    async def test_refresh_failure_keeps_existing_history(self):
        self._seed()
        self.refresh.return_value = False
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", None)

        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "抓取失败" in reply
        assert "前10: 9100" in reply

    @pytest.mark.asyncio
    async def test_single_snapshot(self):
        self._seed(entries=[{"ts": "2026-12-01 12:00:00", "scores": {"10": 9000}}])
        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "快照: 1 个" in reply
        assert "至少需要 2 个" in reply
        self.matcher.send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_text_and_chart(self):
        self._seed()
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", "fake-font")
        self.monkeypatch.setattr(
            q, "_generate_cutoff_trend_chart",
            lambda view, season, tier, windowed=False: Path("/tmp/fake-cutoff.png"),
        )

        await q._handle_cutoff_trend(self.matcher, "")

        message = self.matcher.finish.call_args[0][0]
        text = message.extract_plain_text()
        assert "分数线趋势" in text
        assert "快照: 3 个" in text
        assert "图表: 6小时档" in text
        assert "前10: 9100（较上次 +50，较首次 +100）" in text
        assert "前25: 8400（较上次 -100，较首次 -100）" in text
        images = [seg for seg in message if seg.type == "image"]
        assert len(images) == 1
        self.matcher.send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_font_falls_back_to_text(self):
        self._seed()
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", None)
        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "分数线趋势" in reply
        assert "未找到中文字体" in reply
        self.matcher.send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_chart_failure_falls_back_to_text(self):
        self._seed()
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", "fake-font")

        def boom(*args, **kwargs):
            raise RuntimeError("render failed")

        self.monkeypatch.setattr(q, "_generate_cutoff_trend_chart", boom)
        await q._handle_cutoff_trend(self.matcher, "")
        reply = self.matcher.finish.call_args[0][0]
        assert "趋势图生成失败" in reply

    @pytest.mark.asyncio
    async def test_rejects_season_argument(self):
        await q._handle_cutoff_trend(self.matcher, "8")
        reply = self.matcher.finish.call_args[0][0]
        assert "只统计当前赛季" in reply
        self.refresh.assert_not_awaited()

    def _hourly_entries(self, count):
        base = datetime(2026, 12, 1, 0, 0, 0)
        return [
            {
                "ts": (base + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
                "scores": {"10": 9000 + i},
            }
            for i in range(count)
        ]

    @pytest.mark.asyncio
    async def test_forced_six_hour_tier(self):
        self._seed(entries=self._hourly_entries(30))
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", None)
        await q._handle_cutoff_trend(self.matcher, "6h")
        reply = self.matcher.finish.call_args[0][0]
        assert "图表: 6小时档" in reply

    @pytest.mark.asyncio
    async def test_forced_one_hour_tier(self):
        self._seed(entries=self._hourly_entries(30))
        self.monkeypatch.setattr(q, "CHART_FONT_PATH", None)
        await q._handle_cutoff_trend(self.matcher, "1h")
        reply = self.matcher.finish.call_args[0][0]
        assert "图表: 1小时档" in reply
        assert "仅显示最近一段" in reply

    @pytest.mark.asyncio
    async def test_conflicting_tiers(self):
        await q._handle_cutoff_trend(self.matcher, "1h 6h")
        reply = self.matcher.finish.call_args[0][0]
        assert "档位只能选一个" in reply


class TestCutoffTrendView:
    def _history(self, count, step_hours, start="2026-12-01 00:00:00"):
        base = datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
        return [
            {
                "ts": (base + timedelta(hours=step_hours * i)).strftime("%Y-%m-%d %H:%M:%S"),
                "scores": {"10": 9000 + i},
            }
            for i in range(count)
        ]

    def test_resample_keeps_latest_snapshot_per_hour(self):
        history = [
            {"ts": "2026-12-01 10:05:00", "scores": {"10": 1}},
            {"ts": "2026-12-01 10:55:00", "scores": {"10": 2}},
            {"ts": "2026-12-01 11:10:00", "scores": {"10": 3}},
        ]
        resampled = q._resample_history(history, 3600)
        assert [s["scores"]["10"] for s in resampled] == [2, 3]
        assert len(resampled) == 2

    def test_resample_keeps_latest_snapshot_per_six_hours(self):
        history = [
            {"ts": "2026-12-01 02:10:00", "scores": {"10": 1}},
            {"ts": "2026-12-01 07:50:00", "scores": {"10": 2}},
            {"ts": "2026-12-01 08:10:00", "scores": {"10": 3}},
        ]
        resampled = q._resample_history(history, 6 * 3600)
        assert [s["scores"]["10"] for s in resampled] == [2, 3]

    def test_one_hour_tier_when_points_fit(self):
        history = self._history(12, 1)
        view, tier, windowed = q._select_trend_view(history)
        assert tier == "1小时"
        assert not windowed
        assert len(view) == 12

    def test_one_hour_window_when_still_within_a_day(self):
        history = self._history(23, 1)
        view, tier, windowed = q._select_trend_view(history)
        assert tier == "1小时"
        assert windowed
        assert len(view) == q.TREND_MAX_LABELED_POINTS
        assert view[-1]["scores"] == history[-1]["scores"]

    def test_six_hour_source_keeps_six_hour_tier(self):
        history = self._history(12, 6)
        view, tier, windowed = q._select_trend_view(history)
        assert tier == "6小时"
        assert not windowed
        assert len(view) == 12

    def test_six_hour_tier_when_hourly_is_too_dense(self):
        history = self._history(48, 1)
        view, tier, windowed = q._select_trend_view(history)
        assert tier == "6小时"
        assert not windowed
        assert len(view) <= q.TREND_MAX_LABELED_POINTS
        assert len(view) < 48

    def test_recent_window_when_six_hour_is_still_too_dense(self):
        history = self._history(30 * 24, 1)
        view, tier, windowed = q._select_trend_view(history)
        assert tier == "6小时"
        assert windowed
        assert len(view) == q.TREND_MAX_LABELED_POINTS
        # 窗口是最新的一段
        assert view[-1]["scores"] == history[-1]["scores"]

    def test_axis_format_only_time_or_date_plus_time(self):
        hourly = self._history(12, 1)
        view, _, _ = q._select_trend_view(hourly)
        assert q._trend_axis_format(view) == "%H:%M"

        # 即使总跨度不到 2 天，只要跨过午夜就必须带日期
        crossing = self._history(6, 1, start="2026-12-01 20:00:00")
        view, _, _ = q._select_trend_view(crossing)
        assert q._trend_axis_format(view) == "%m-%d\n%H:%M"

        # 正好跨两天
        two_days = self._history(9, 6)
        view, _, _ = q._select_trend_view(two_days)
        assert q._trend_axis_format(view) == "%m-%d\n%H:%M"

        dense = self._history(30 * 24, 1)
        view, _, _ = q._select_trend_view(dense)
        assert q._trend_axis_format(view) == "%m-%d\n%H:%M"

    def test_view_description(self):
        history = self._history(12, 1)
        view, tier, windowed = q._select_trend_view(history)
        line = q._format_trend_view(view, tier, windowed)
        assert "图表: 1小时档 · 12 个点" in line

        dense = self._history(30 * 24, 1)
        view, tier, windowed = q._select_trend_view(dense)
        line = q._format_trend_view(view, tier, windowed)
        assert "6小时档" in line
        assert "仅显示最近一段" in line


class TestTutorialText:
    def test_mentions_archive_and_average_features(self):
        text = q.TUTORIAL_TEXT
        for token in (
            "归档战绩", "保存战绩", "历史战绩", "往期战绩", "赛季战绩",
            "删除归档", "删除历史", "纯均胜", "旧版均胜", "历史归档",
            "分数线趋势", "分数线走势", "自动抓取最新数据",
            "每小时自动抓取", "1小时/6小时两档", "只画最近一段",
            "1h|6h", "自动选", "当前赛季", "双纵轴",
        ):
            assert token in text

    def test_clear_is_documented_as_keeping_archives(self):
        assert "清空当前战绩（历史归档不受影响）" in q.TUTORIAL_TEXT
