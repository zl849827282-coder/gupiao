# -*- coding: utf-8 -*-
"""Tests for name_to_code_resolver.

Covers:
- Local mapping (STOCK_NAME_MAP reverse)
- Code format boundary (_is_code_like, _normalize_code)
- Pinyin match (when pypinyin available)
- AkShare fallback (mocked)
- Fuzzy match (difflib)
- Ambiguous names return None
- resolve_name_to_code_list: multi-candidate resolution
"""

import pytest
from unittest.mock import patch

from src.services.name_to_code_resolver import (
    resolve_name_to_code,
    resolve_name_to_code_list,
    _is_code_like,
    _normalize_code,
    _build_reverse_map_no_duplicates,
)


# ---------------------------------------------------------------------------
# _is_code_like
# ---------------------------------------------------------------------------

class TestIsCodeLike:
    def test_a_share_5_digits(self):
        assert _is_code_like("60051") is True
        assert _is_code_like("600519") is True

    def test_a_share_6_digits(self):
        assert _is_code_like("300750") is True

    def test_bse_with_exchange_hint(self):
        assert _is_code_like("920493.BJ") is True
        assert _is_code_like("BJ920493") is True

    def test_bj_exchange_hint_rejects_non_bse_code(self):
        assert _is_code_like("600519.BJ") is False
        assert _is_code_like("BJ600519") is False

    def test_hk_5_digits(self):
        assert _is_code_like("00700") is True

    def test_us_stock_letters(self):
        assert _is_code_like("AAPL") is True
        assert _is_code_like("TSLA") is True
        assert _is_code_like("BRK.B") is True

    def test_rejects_non_code(self):
        assert _is_code_like("贵州茅台") is False
        assert _is_code_like("1234") is False  # too short
        assert _is_code_like("1234567") is False  # too long
        assert _is_code_like("") is False
        assert _is_code_like("   ") is False


# ---------------------------------------------------------------------------
# _normalize_code
# ---------------------------------------------------------------------------

class TestNormalizeCode:
    def test_preserves_valid_a_share(self):
        assert _normalize_code("600519") == "600519"
        assert _normalize_code("  600519  ") == "600519"

    def test_strips_suffix(self):
        assert _normalize_code("600519.SH") == "600519"
        assert _normalize_code("000001.SZ") == "000001"
        assert _normalize_code("920493.BJ") == "920493"

    def test_strips_bse_prefix(self):
        assert _normalize_code("BJ920493") == "920493"

    def test_bj_exchange_hint_rejects_non_bse_code(self):
        assert _normalize_code("600519.BJ") is None
        assert _normalize_code("BJ600519") is None

    def test_preserves_us_stock(self):
        assert _normalize_code("AAPL") == "AAPL"
        assert _normalize_code("brk.b") == "BRK.B"

    def test_returns_none_for_invalid(self):
        assert _normalize_code("") is None
        assert _normalize_code("1234") is None
        assert _normalize_code("贵州茅台") is None


# ---------------------------------------------------------------------------
# _build_reverse_map_no_duplicates
# ---------------------------------------------------------------------------

class TestBuildReverseMapNoDuplicates:
    def test_excludes_ambiguous_names(self):
        # "阿里巴巴" maps to both BABA and 09988
        code_to_name = {"BABA": "阿里巴巴", "09988": "阿里巴巴", "600519": "贵州茅台"}
        result = _build_reverse_map_no_duplicates(code_to_name)
        assert "阿里巴巴" not in result
        assert result.get("贵州茅台") == "600519"

    def test_includes_unique_names(self):
        code_to_name = {"600519": "贵州茅台", "00700": "腾讯控股"}
        result = _build_reverse_map_no_duplicates(code_to_name)
        assert result["贵州茅台"] == "600519"
        assert result["腾讯控股"] == "00700"


# ---------------------------------------------------------------------------
# resolve_name_to_code
# ---------------------------------------------------------------------------

class TestResolveNameToCode:
    def test_code_like_input_returned_normalized(self):
        assert resolve_name_to_code("600519") == "600519"
        assert resolve_name_to_code("600519.SH") == "600519"
        assert resolve_name_to_code("920493.BJ") == "920493"
        assert resolve_name_to_code("  AAPL  ") == "AAPL"

    def test_local_map_exact_match(self):
        assert resolve_name_to_code("贵州茅台") == "600519"
        assert resolve_name_to_code("腾讯控股") == "00700"

    def test_returns_none_for_empty_or_invalid_input(self):
        assert resolve_name_to_code("") is None
        assert resolve_name_to_code("   ") is None
        assert resolve_name_to_code(None) is None  # type: ignore

    def test_ambiguous_name_returns_none(self):
        # "阿里巴巴" maps to both BABA and 09988 in STOCK_NAME_MAP
        assert resolve_name_to_code("阿里巴巴") is None

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_akshare_fallback_when_not_in_local(self, mock_akshare):
        mock_akshare.return_value = {"平安银行": "000001"}
        # 000001 is in local map as 平安银行, so we use a name that's only in akshare
        # Actually local has 000001 -> 平安银行. So "平安银行" would hit local first.
        # Use a name not in STOCK_NAME_MAP - e.g. some A-share only in AkShare
        mock_akshare.return_value = {"浦发银行": "600000"}
        result = resolve_name_to_code("浦发银行")
        assert result == "600000"
        mock_akshare.assert_called()

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_fuzzy_match_fallback(self, mock_akshare):
        mock_akshare.return_value = {"贵州茅台": "600519"}
        # Typo: 贵州茅苔 -> should fuzzy match 贵州茅台
        result = resolve_name_to_code("贵州茅苔")
        assert result == "600519"

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_returns_none_when_no_match(self, mock_akshare):
        mock_akshare.return_value = {}
        result = resolve_name_to_code("不存在的股票名称xyz")
        assert result is None

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_skips_akshare_for_non_cjk_garbage_input(self, mock_akshare):
        result = resolve_name_to_code("aaaaaaa")
        assert result is None
        mock_akshare.assert_not_called()


# ---------------------------------------------------------------------------
# resolve_name_to_code_list
# ---------------------------------------------------------------------------


def _codes(results):
    """Extract just the code list from results for concise assertions."""
    return [r["code"] for r in results]


def _names(results):
    """Extract just the name list from results."""
    return [r["name"] for r in results]


def _markets(results):
    """Extract just the market list from results."""
    return [r["market"] for r in results]


class TestResolveNameToCodeList:
    """Tests for resolve_name_to_code_list — multi-candidate resolution."""

    # --- empty / invalid input ---

    def test_empty_input_returns_empty(self):
        assert resolve_name_to_code_list("") == []
        assert resolve_name_to_code_list("   ") == []
        assert resolve_name_to_code_list(None) == []  # type: ignore

    # --- code-like input (step 1) ---

    def test_code_like_a_share_6_digits(self):
        """600001 -> [600001(a股)]"""
        r = resolve_name_to_code_list("600001")
        assert _codes(r) == ["600001"]
        assert _names(r) == ["600001"]  # not in STOCK_NAME_MAP → name = code
        assert _markets(r) == ["a"]

    def test_code_like_us_ticker(self):
        """HKD -> [HKD(us)]"""
        r = resolve_name_to_code_list("HKD")
        assert _codes(r) == ["HKD"]
        assert _names(r) == ["HKD"]
        assert _markets(r) == ["us"]

    def test_code_like_a_share_with_suffix(self):
        """600519.SH -> [600519(a股)]"""
        r = resolve_name_to_code_list("600519.SH")
        assert _codes(r) == ["600519"]
        assert _names(r) == ["贵州茅台"]  # resolved from STOCK_NAME_MAP

    # --- market prefix / suffix (step 0 + 1b) ---

    def test_a_share_prefix_with_code(self):
        """A股600001 -> [600001(a股)]"""
        r = resolve_name_to_code_list("A股600001")
        assert _codes(r) == ["600001"]
        assert _markets(r) == ["a"]

    def test_us_market_prefix_with_code(self):
        """美股HKD -> [HKD(us)]"""
        r = resolve_name_to_code_list("美股HKD")
        assert _codes(r) == ["HKD"]
        assert _markets(r) == ["us"]

    def test_hk_single_char_suffix_with_code(self):
        """09988港 -> [阿里巴巴hk]"""
        r = resolve_name_to_code_list("09988港")
        assert _codes(r) == ["09988"]
        assert _names(r) == ["阿里巴巴"]
        assert _markets(r) == ["hk"]

    # --- market prefix/suffix contradiction (step 1b + filter) ---

    def test_hk_market_prefix_with_us_code_returns_empty(self):
        """港股BABA -> [] — BABA is US stock, user asks for HK"""
        r = resolve_name_to_code_list("港股BABA")
        assert r == []

    def test_hk_market_suffix_with_us_code_returns_empty(self):
        """BABA港股 -> [] — BABA is US stock, user asks for HK"""
        r = resolve_name_to_code_list("BABA港股")
        assert r == []

    def test_a_market_prefix_with_hk_code_returns_empty(self):
        """A股09988 -> [] — 09988 is HK stock, user asks for A-share"""
        r = resolve_name_to_code_list("A股09988")
        assert r == []

    def test_a_market_suffix_with_hk_code_returns_empty(self):
        """09988A股 -> [] — 09988 is HK stock, user asks for A-share"""
        r = resolve_name_to_code_list("09988A股")
        assert r == []

    # --- exact name match (step 2) ---

    def test_exact_name_match(self):
        """贵州茅台 -> [贵州茅台(a)]"""
        r = resolve_name_to_code_list("贵州茅台")
        assert _codes(r) == ["600519"]
        assert _names(r) == ["贵州茅台"]
        assert _markets(r) == ["a"]

    # --- substring match (step 4) ---

    def test_substring_match_single(self):
        """茅台 -> [贵州茅台]"""
        r = resolve_name_to_code_list("茅台")
        assert _codes(r) == ["600519"]
        assert _names(r) == ["贵州茅台"]

    def test_substring_match_multiple_dongfang(self):
        """东方 -> substring match, 东方财富 at minimum"""
        r = resolve_name_to_code_list("东方")
        assert len(r) >= 1
        assert len(r) <= 5
        codes = _codes(r)
        assert "300059" in codes  # 东方财富
        # 东方 should not include unrelated stocks
        for entry in r:
            assert "东方" in entry["name"]

    # --- ambiguous name (step 3) ---

    def test_ambiguous_name_returns_all(self):
        """阿里巴巴 -> [阿里巴巴hk, 阿里巴巴us]"""
        r = resolve_name_to_code_list("阿里巴巴")
        assert len(r) == 2
        assert _codes(r) == ["09988", "BABA"]  # HK first, then US
        assert _names(r) == ["阿里巴巴", "阿里巴巴"]
        assert _markets(r) == ["hk", "us"]

    def test_substring_ali_finds_both(self):
        """阿里 -> [阿里巴巴hk, 阿里巴巴us]"""
        r = resolve_name_to_code_list("阿里")
        assert len(r) == 2
        assert _codes(r) == ["09988", "BABA"]
        assert _names(r) == ["阿里巴巴", "阿里巴巴"]

    # --- market suffix/prefix filter (step 0 + filter) ---

    def test_substring_with_hk_market_suffix(self):
        """阿里港股 -> [阿里巴巴hk]"""
        r = resolve_name_to_code_list("阿里港股")
        assert len(r) == 1
        assert _codes(r) == ["09988"]
        assert _names(r) == ["阿里巴巴"]
        assert _markets(r) == ["hk"]

    def test_substring_with_hk_market_prefix(self):
        """港股阿里 -> [阿里巴巴hk]"""
        r = resolve_name_to_code_list("港股阿里")
        assert len(r) == 1
        assert _codes(r) == ["09988"]
        assert _names(r) == ["阿里巴巴"]
        assert _markets(r) == ["hk"]

    # --- pinyin-substring fuzzy match (step 5) ---

    def test_pinyin_substring_typo(self):
        """毛台 -> [贵州茅台] (pinyin: maotai in guizhoumaotai)"""
        r = resolve_name_to_code_list("毛台")
        assert len(r) >= 1
        assert "600519" in _codes(r)
        # name should be 贵州茅台 or 茅台
        assert any("茅台" in n for n in _names(r))

    # --- difflib fuzzy match (step 7) ---

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_fuzzy_match_typo(self, mock_akshare):
        """贵州茅苔 -> fuzzy match to 贵州茅台"""
        mock_akshare.return_value = {}
        r = resolve_name_to_code_list("贵州茅苔")
        assert len(r) >= 1
        assert "600519" in _codes(r)

    # --- result cap at 5 ---

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_result_capped_at_5(self, mock_akshare):
        """Simulate many matches and verify cap at 5."""
        mock_akshare.return_value = {
            "东方航空": "600115",
            "东方通信": "600776",
            "东方电气": "600875",
            "东方集团": "600811",
            "东方明珠": "600832",
            "东方铁塔": "002545",
            "东方雨虹": "002271",
        }
        r = resolve_name_to_code_list("东方")
        assert len(r) <= 5

    # --- substring with mocked data for 常山 ---

    def test_substring_changshan_with_mocked_map(self):
        """常山 -> [常山北明, 常山药业]"""
        extra = {
            "000158": "常山北明",
            "300255": "常山药业",
        }
        with patch(
            "src.services.name_to_code_resolver.STOCK_NAME_MAP",
            {**extra},  # minimal map so no other noise
        ):
            # We also need to rebuild the module-level caches for the test.
            # Patch the cached indexes directly.
            with patch(
                "src.services.name_to_code_resolver._LOCAL_REVERSE_MAP",
                {"常山北明": "000158", "常山药业": "300255"},
            ), patch(
                "src.services.name_to_code_resolver._LOCAL_AMBIGUOUS_ENTRIES",
                {},
            ), patch(
                "src.services.name_to_code_resolver._LOCAL_AMBIGUOUS_NAMES",
                set(),
            ), patch(
                "src.services.name_to_code_resolver._get_akshare_name_to_code",
                return_value={},
            ):
                r = resolve_name_to_code_list("常山")
                codes = _codes(r)
                assert "000158" in codes
                assert "300255" in codes
                assert len(r) == 2
                assert _names(r) == ["常山北明", "常山药业"]
