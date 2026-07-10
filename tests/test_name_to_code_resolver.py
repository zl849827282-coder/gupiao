# -*- coding: utf-8 -*-
"""Tests for name_to_code_resolver.

Covers:
- Local mapping (STOCK_NAME_MAP reverse)
- Code format boundary (_is_code_like, _normalize_code)
- Pinyin match (when pypinyin available)
- AkShare fallback (mocked)
- Fuzzy match (difflib)
- Ambiguous names return None
- resolve_name_to_code_list (multi-candidate, market-sorted)
- Market suffix disambiguation
"""

import pytest
from unittest.mock import patch

from src.services.name_to_code_resolver import (
    resolve_name_to_code,
    resolve_name_to_code_list,
    _infer_market_from_code,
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
# _infer_market_from_code
# ---------------------------------------------------------------------------

class TestInferMarketFromCode:
    def test_us_ticker_with_dot(self):
        """BRK.B, AAPL.US 等带点的代码应识别为美股"""
        assert _infer_market_from_code("BRK.B") == "us"
        assert _infer_market_from_code("brk.b") == "us"
        assert _infer_market_from_code("AAPL") == "us"
        assert _infer_market_from_code("TSLA") == "us"

    def test_cn_and_hk(self):
        assert _infer_market_from_code("600519") == "a"
        assert _infer_market_from_code("00700") == "hk"
        assert _infer_market_from_code("HK00700") == "hk"

    def test_hk_prefix_only_with_digits(self):
        """HK 前缀仅当后接数字时才判为港股，HKD/HK 纯字母是美股"""
        assert _infer_market_from_code("HK00700") == "hk"
        assert _infer_market_from_code("HKD") == "us"
        assert _infer_market_from_code("HK") == "us"

    def test_tw_jp_kr_exchanges(self):
        """台/日/韩交易所后缀应正确识别"""
        assert _infer_market_from_code("2330.TW") == "tw"
        assert _infer_market_from_code("2330.TWO") == "tw"
        assert _infer_market_from_code("7203.T") == "jp"
        assert _infer_market_from_code("005930.KS") == "kr"
        assert _infer_market_from_code("005930.KQ") == "kr"

    def test_empty_or_unknown(self):
        assert _infer_market_from_code("") == ""
        assert _infer_market_from_code("??") == ""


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
# resolve_name_to_code_list — 多候选列表解析
# ---------------------------------------------------------------------------


def _assert_in_list(
    results, code, name=None, market=None, msg=None,
):
    """Assert that *results* contains an entry matching the given fields."""
    for entry in results:
        if entry["code"] != code:
            continue
        if name is not None and entry["name"] != name:
            continue
        if market is not None and entry["market"] != market:
            continue
        return  # all matched
    details = [(e["code"], e["name"], e["market"]) for e in results]
    pytest.fail(
        f"{msg or 'entry not found'}: expected ({code}, {name}, {market}), "
        f"got {details}"
    )


class TestResolveNameToCodeList:
    """测试多候选列表解析（本地 STOCK_NAME_MAP 数据）。"""

    def test_empty_input(self):
        assert resolve_name_to_code_list("") == []
        assert resolve_name_to_code_list(None) == []  # type: ignore

    def test_code_input_single_result(self):
        results = resolve_name_to_code_list("600519")
        assert len(results) == 1
        assert results[0] == {"code": "600519", "name": "600519", "market": "a"}

    def test_code_input_with_suffix(self):
        results = resolve_name_to_code_list("600519.SH")
        assert len(results) == 1
        assert results[0]["code"] == "600519"

    def test_us_ticker_single_result(self):
        results = resolve_name_to_code_list("AAPL")
        assert len(results) == 1
        assert results[0] == {"code": "AAPL", "name": "AAPL", "market": "us"}

    # ---- 跨市场歧义 ----

    def test_ali_cross_market_hk_and_us(self):
        """阿里 → 港股(09988) + 美股(BABA)，A股优先在前"""
        results = resolve_name_to_code_list("阿里")
        _assert_in_list(results, "09988", market="hk")
        _assert_in_list(results, "BABA", market="us")
        # 港股应在美股前
        hk_idx = next(i for i, e in enumerate(results) if e["code"] == "09988")
        us_idx = next(i for i, e in enumerate(results) if e["code"] == "BABA")
        assert hk_idx < us_idx, (
            f"港股(09988) should come before 美股(BABA), got {results}"
        )

    def test_ali_hk_suffix_disambiguates(self):
        """阿里港股 → 仅港股 09988"""
        results = resolve_name_to_code_list("阿里港股")
        assert len(results) == 1
        assert results[0]["code"] == "09988"
        assert results[0]["market"] == "hk"

    def test_ali_hk_prefix_disambiguates(self):
        """港股阿里 → 仅港股 09988（市场前缀）"""
        results = resolve_name_to_code_list("港股阿里")
        assert len(results) == 1
        assert results[0]["code"] == "09988"
        assert results[0]["market"] == "hk"

    # ---- 子串匹配 ----

    def test_maotai_substring_match(self):
        """茅台 → 贵州茅台 (600519)"""
        results = resolve_name_to_code_list("茅台")
        _assert_in_list(results, "600519", name="贵州茅台", market="a")

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_changshan_two_a_shares(self, mock_akshare):
        """常山 → 常山北明 + 常山药业（AkShare 兜底）"""
        mock_akshare.return_value = {
            "常山北明": "000158",
            "常山药业": "300255",
        }
        results = resolve_name_to_code_list("常山")
        codes = {e["code"] for e in results}
        assert "000158" in codes, f"Expected 常山北明(000158) in {results}"
        assert "300255" in codes, f"Expected 常山药业(300255) in {results}"
        # 均为A股
        for e in results:
            assert e["market"] == "a"

    def test_dongfang_limit_5(self):
        """东方 → 最多 5 条结果"""
        results = resolve_name_to_code_list("东方")
        assert len(results) <= 5
        assert len(results) >= 1, f"Expected at least 1 result for '东方', got {results}"
        # 全部为A股
        for e in results:
            assert e["market"] == "a", (
                f"All '东方' results should be A-share, got {e}"
            )

    # ---- 市场排序 ----

    def test_market_sort_order(self):
        """多市场结果按 A股 → 港股 → 美股 排序"""
        results = resolve_name_to_code_list("阿里")
        markets = [e["market"] for e in results]
        # 验证排序：先出现的市场序号不大于后出现的
        order = {"a": 0, "hk": 1, "us": 2}
        for i in range(len(markets) - 1):
            assert order.get(markets[i], 99) <= order.get(markets[i + 1], 99), (
                f"Market order violation at index {i}: {markets}"
            )

    # ---- 确定性名称 ----

    def test_exact_name_single_result(self):
        """全名精确匹配返回单个结果"""
        results = resolve_name_to_code_list("贵州茅台")
        _assert_in_list(results, "600519", name="贵州茅台", market="a")

    # ---- 代码格式带市场提示（市场由代码推断，提示仅用于过滤） ----

    def test_code_with_market_suffix(self):
        """600519A股 → 代码 600519 市场 a，提示 a 匹配 → 返回"""
        results = resolve_name_to_code_list("600519A股")
        assert len(results) == 1
        assert results[0]["code"] == "600519"
        assert results[0]["market"] == "a"

    def test_code_with_market_prefix(self):
        """美股BABA → 代码 BABA 市场 us，提示 us 匹配 → 返回"""
        results = resolve_name_to_code_list("美股BABA")
        assert len(results) == 1
        assert results[0]["code"] == "BABA"
        assert results[0]["market"] == "us"

    def test_code_market_hint_conflict_suffix(self):
        """美股600519 → 代码市场 a ≠ 提示 us，过滤后返回空"""
        results = resolve_name_to_code_list("美股600519")
        assert results == []

    def test_code_market_hint_conflict_prefix(self):
        """A股BABA → 代码市场 us ≠ 提示 a，过滤后返回空"""
        results = resolve_name_to_code_list("A股BABA")
        assert results == []

    def test_hkd_is_us_not_hk(self):
        """HKD 是美股代码，不应被 HK 前缀误判为港股"""
        results = resolve_name_to_code_list("HKD")
        assert len(results) == 1
        assert results[0]["code"] == "HKD"
        assert results[0]["market"] == "us"

    def test_hkd_us_suffix_consistent(self):
        """美股HKD → 代码推断 us，提示 us 匹配 → 返回 HKD"""
        results = resolve_name_to_code_list("美股HKD")
        assert len(results) == 1
        assert results[0]["code"] == "HKD"
        assert results[0]["market"] == "us"

    # ---- 带 market 后缀过滤 ----

    def test_maotai_suffix_noop(self):
        """茅台A股（无其他市场冲突）"""
        results = resolve_name_to_code_list("茅台A股")
        assert len(results) >= 1
        for e in results:
            assert e["market"] == "a"

    # ---- AkShare mock: 调用条件 ----

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_non_cjk_skips_akshare(self, mock_akshare):
        """纯英文输入应跳过 AkShare，避免无谓的网络调用"""
        mock_akshare.return_value = {}
        results = resolve_name_to_code_list("notfound")
        assert results == []
        mock_akshare.assert_not_called()

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_local_result_skips_akshare(self, mock_akshare):
        """本地名称匹配命中时不调用 AkShare（仅本地无结果时兜底）"""
        mock_akshare.return_value = {}
        # "茅台" 本地子串匹配到贵州茅台，不应触发 AkShare
        results = resolve_name_to_code_list("茅台")
        assert len(results) >= 1
        _assert_in_list(results, "600519", name="贵州茅台", market="a")
        mock_akshare.assert_not_called()

    # ---- AkShare mock: 三花 ----

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_sanhua_akshare_a_share(self, mock_akshare):
        """三花 → A股（通过 AkShare）"""
        mock_akshare.return_value = {
            "三花智控": "002050",
            "三花股份": "002050",
        }
        results = resolve_name_to_code_list("三花")
        _assert_in_list(results, "002050", name="三花智控", market="a")

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_sanhua_hk_suffix_empty_when_no_hk_data(self, mock_akshare):
        """三花港股 → market=hk 时跳过 AkShare（仅提供 A 股），本地无港股 → 空"""
        mock_akshare.return_value = {
            "三花智控": "002050",
        }
        results = resolve_name_to_code_list("三花港股")
        assert len(results) == 0
        mock_akshare.assert_not_called()

    @patch("src.services.name_to_code_resolver._get_akshare_name_to_code")
    def test_sanhua_akshare_substring_multiple(self, mock_akshare):
        """三花子串匹配到 AkShare 中的多个结果"""
        mock_akshare.return_value = {
            "三花智控": "002050",
            "三花控股": "002050",  # same code → dedup
            "三花集团": "000001",  # different code
        }
        results = resolve_name_to_code_list("三花")
        codes = {e["code"] for e in results}
        assert "002050" in codes
        assert "000001" in codes
