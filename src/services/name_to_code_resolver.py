# -*- coding: utf-8 -*-
"""
===================================
Name-to-Code Resolution Engine
===================================

Resolve stock name to code: local mapping + pinyin + AkShare fallback + fuzzy matching.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from typing import Dict, List, Optional, Set, Tuple

from src.data.stock_mapping import STOCK_NAME_MAP
from src.services.stock_code_utils import is_code_like, normalize_code

logger = logging.getLogger(__name__)

# AkShare result cache: (timestamp, name_to_code_dict)
_akshare_cache: Optional[tuple[float, Dict[str, str]]] = None
_AKSHARE_CACHE_TTL = 1800  # 30 MIN


def _contains_cjk(text: str) -> bool:
    """Return True when text contains CJK characters."""
    return any("\u3400" <= ch <= "\u9fff" for ch in text)


def _is_code_like(s: str) -> bool:
    """Backward-compatible wrapper of shared code-like check."""
    return is_code_like(s)


def _normalize_code(raw: str) -> Optional[str]:
    """Backward-compatible wrapper of shared code normalization."""
    return normalize_code(raw)


def _build_reverse_map_no_duplicates(
    code_to_name: Dict[str, str],
) -> Dict[str, str]:
    """
    Build name -> code map. If a name maps to multiple codes (ambiguous), exclude it.
    """
    name_to_codes: Dict[str, Set[str]] = {}
    for code, name in code_to_name.items():
        if not name or not code:
            continue
        name = name.strip()
        if name not in name_to_codes:
            name_to_codes[name] = set()
        name_to_codes[name].add(code)
    # Only include names with exactly one code
    return {name: next(iter(codes)) for name, codes in name_to_codes.items() if len(codes) == 1}


def _infer_market_from_code(code: str) -> str:
    """根据代码格式推断市场: a / hk / us / tw / jp / kr / ""。"""
    if not code:
        return ""
    code_upper = code.upper()
    if re.match(r'^HK\d{1,5}$', code_upper):
        return "hk"
    if code_upper.endswith(".T"):
        return "jp"
    if code_upper.endswith(".TW") or code_upper.endswith(".TWO"):
        return "tw"
    if code_upper.endswith(".KS") or code_upper.endswith(".KQ"):
        return "kr"
    if re.match(r'^\d{5}$', code_upper):
        return "hk"
    if re.match(r'^\d{6}$', code_upper):
        return "a"
    if re.match(r'^[A-Z]{1,5}(\.[A-Z]{1,3})?$', code_upper):
        return "us"
    return ""


# 市场指示符按长度降序（长优先匹配，如"港股"优先于"港"）
_MARKET_INDICATORS: List[Tuple[str, str]] = sorted(
    [("A股", "a"), ("港股", "hk"), ("H股", "hk"), ("美股", "us"), ("港", "hk")],
    key=lambda x: len(x[0]), reverse=True,
)


def _parse_input(s: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """将输入拆解为 (code, market, name) 三元组。

    输入仅由代码(数字/字母)、市场(字母/汉字)、名字(汉字/字母/数字)
    三种元素组成。至多返回一个 code 或 name，外加可选的市场标记。
    """
    for indicator, mkt in _MARKET_INDICATORS:
        # 后缀形式: "阿里港股", "09988港"
        if s.endswith(indicator) and len(s) > len(indicator):
            rest = s[:-len(indicator)]
            if len(indicator) == 1 and not _is_code_like(rest):
                continue  # "港"仅当紧邻代码时才算市场指示符，避免误匹配"香港"
            return (rest, mkt, None) if _is_code_like(rest) else (None, mkt, rest)
        # 前缀形式: "港股阿里", "港09988"
        if s.startswith(indicator) and len(s) > len(indicator):
            rest = s[len(indicator):]
            if len(indicator) == 1 and not _is_code_like(rest):
                continue
            return (rest, mkt, None) if _is_code_like(rest) else (None, mkt, rest)
    # 无市场指示符
    if _is_code_like(s):
        return (s, None, None)
    return (None, None, s)


def _build_local_name_indexes(code_to_name: Dict[str, str]) -> Tuple[Dict[str, str], Set[str]]:
    """
    Build cached local lookup structures:
    - unique name -> code
    - ambiguous names that should fail fast
    """
    name_to_codes: Dict[str, Set[str]] = {}
    for code, name in code_to_name.items():
        if not name or not code:
            continue
        normalized_name = name.strip()
        if not normalized_name:
            continue
        name_to_codes.setdefault(normalized_name, set()).add(code)

    unique_names = {
        name: next(iter(codes))
        for name, codes in name_to_codes.items()
        if len(codes) == 1
    }
    ambiguous_names = {
        name
        for name, codes in name_to_codes.items()
        if len(codes) > 1
    }
    return unique_names, ambiguous_names


_LOCAL_REVERSE_MAP, _LOCAL_AMBIGUOUS_NAMES = _build_local_name_indexes(STOCK_NAME_MAP)

# Extended ambiguous index for resolve_name_to_code_list:
# name → list of (code, market) for disambiguation by market suffix.
_LOCAL_AMBIGUOUS_ENTRIES: Dict[str, List[Tuple[str, str]]] = {}
for _name in _LOCAL_AMBIGUOUS_NAMES:
    _codes = sorted(
        code for code, nm in STOCK_NAME_MAP.items() if nm and nm.strip() == _name
    )
    if len(_codes) > 1:
        _LOCAL_AMBIGUOUS_ENTRIES[_name] = [
            (code, _infer_market_from_code(code)) for code in _codes
        ]


def _get_akshare_name_to_code() -> Optional[Dict[str, str]]:
    """Fetch A-share name->code from AkShare, with cache."""
    global _akshare_cache
    now = time.time()
    if _akshare_cache is not None and (now - _akshare_cache[0]) < _AKSHARE_CACHE_TTL:
        return _akshare_cache[1]
    try:
        import akshare as ak

        df = ak.stock_info_a_code_name()
        if df is None or df.empty:
            return None
        code_to_name = {}
        for _, row in df.iterrows():
            code = row.get("code")
            name = row.get("name")
            if code is None or name is None:
                continue
            code_str = str(code).strip()
            # Strip .SH/.SZ suffix
            if "." in code_str:
                base, suffix = code_str.rsplit(".", 1)
                if suffix.upper() in ("SH", "SZ", "SS") and base.isdigit():
                    code_str = base
            code_to_name[code_str] = str(name).strip()
        result = _build_reverse_map_no_duplicates(code_to_name)
        _akshare_cache = (now, result)
        logger.info(f"[NameResolver] AkShare cache loaded: {len(result)} name->code mappings")
        return result
    except Exception as e:
        logger.warning(f"[NameResolver] AkShare fallback failed: {e}")
        return None


def _is_single_char_typo(input_name: str, candidate_name: str) -> bool:
    """Return True when two names only differ by one character position."""
    if not input_name or not candidate_name:
        return False
    if len(input_name) != len(candidate_name):
        return False
    # Keep typo fallback conservative: only for names with enough signal.
    if len(input_name) < 3:
        return False
    diff = sum(1 for a, b in zip(input_name, candidate_name) if a != b)
    return diff == 1


def resolve_name_to_code(name: str) -> Optional[str]:
    """
    Resolve stock name to code.

    Strategy (in order):
    1. If input looks like a code (5-6 digits or 1-5 letters), return it normalized.
    2. Local STOCK_NAME_MAP reverse (exclude ambiguous names).
    3. Pinyin match against local names.
    4. AkShare online fallback (A-shares).
    5. Fuzzy match (difflib).
    6. Return None.

    Args:
        name: Stock name or code string.

    Returns:
        Resolved stock code, or None if ambiguous/failed.
    """
    if not name or not isinstance(name, str):
        return None
    s = name.strip()
    if not s:
        return None

    # 1. Input looks like code
    if _is_code_like(s):
        return _normalize_code(s)

    # 2. Local reverse map (no duplicates)
    local_reverse = _LOCAL_REVERSE_MAP
    if s in local_reverse:
        return local_reverse[s]
    if s in _LOCAL_AMBIGUOUS_NAMES:
        logger.debug(f"[NameResolver] 命中本地歧义名称，快速返回 None: {s}")
        return None

    # 3. Pinyin match (exact)
    try:
        from pypinyin import lazy_pinyin

        input_pinyin = "".join(lazy_pinyin(s)).lower()
        for local_name, code in local_reverse.items():
            local_pinyin = "".join(lazy_pinyin(local_name)).lower()
            if input_pinyin == local_pinyin:
                return code
    except ImportError:
        pass
    except Exception as e:
        logger.debug(f"[NameResolver] Pinyin match failed: {e}")

    # Skip AkShare/fuzzy fallback for non-CJK free text such as random Latin noise.
    # These paths are expensive and only meaningfully help Chinese stock names.
    if not _contains_cjk(s):
        logger.debug(f"[NameResolver] Skip CJK-only fallbacks for non-CJK input: {s}")
        return None

    # 4. AkShare fallback
    akshare_map = _get_akshare_name_to_code()
    if akshare_map and s in akshare_map:
        logger.debug(f"[NameResolver] 命中 AkShare 映射: {s} -> {akshare_map[s]}")
        return akshare_map[s]

    # 5. Fuzzy match (local + akshare, local takes precedence)
    all_name_to_code = dict(local_reverse)
    if akshare_map:
        all_name_to_code.update(akshare_map)
    # Skip fuzzy matching for very short inputs (<=2 chars) to avoid false positives,
    # e.g. '中国' matching arbitrary company names in a pool of 5000+ stocks.
    # Use a higher cutoff (0.8) to reduce mis-hits on longer inputs as well.
    if len(s) > 2:
        names = list(all_name_to_code.keys())
        matches = difflib.get_close_matches(s, names, n=1, cutoff=0.8)
        if matches:
            logger.debug(f"[NameResolver] 命中模糊匹配: input={s}, matched={matches[0]}")
            return all_name_to_code[matches[0]]

        # Conservative fallback for one-character typo in medium/long names.
        # This keeps the strict default threshold while fixing obvious misspellings
        # such as "贵州茅苔" -> "贵州茅台".
        typo_matches = difflib.get_close_matches(s, names, n=1, cutoff=0.7)
        if typo_matches and _is_single_char_typo(s, typo_matches[0]):
            logger.debug(f"[NameResolver] 命中单字误写兜底: input={s}, matched={typo_matches[0]}")
            return all_name_to_code[typo_matches[0]]

    logger.debug(f"[NameResolver] 解析失败: {s}")
    return None


# 市场排序优先级: A股 → 港股 → 美股 → 台股 → 日股 → 韩股
_MARKET_ORDER: Dict[str, int] = {"a": 0, "hk": 1, "us": 2, "tw": 3, "jp": 4, "kr": 5}


def resolve_name_to_code_list(name: str) -> List[Dict[str, str]]:
    """将股票名称或代码解析为候选代码列表（最多 5 条，按 A股→港股→美股 排序）。

    输入可附带市场指示符（如 "阿里港股"、"A股600001"）以过滤结果。
    策略：解析 → 代码直查 → 名称精确/歧义/子串 → 拼音/akshare/模糊。
    """
    if not name or not isinstance(name, str):
        return []
    s = name.strip()
    if not s:
        return []

    # Phase 1: 解析输入为 (code, market, name) 三元组
    code_part, market, name_part = _parse_input(s)

    results: Dict[str, Dict[str, str]] = {}

    def _add(code: str, display_name: str) -> None:
        if code not in results:
            results[code] = {
                "code": code,
                "name": display_name,
                "market": _infer_market_from_code(code),
            }

    # Phase 2: 解析
    # -- 2a. 代码元素 --
    if code_part:
        normalized = _normalize_code(code_part)
        if not normalized:
            return []
        inferred_mkt = _infer_market_from_code(normalized)
        if market and market != inferred_mkt:  # 市场矛盾：如"A股09988"
            return []
        _add(normalized, STOCK_NAME_MAP.get(normalized, normalized))
        return list(results.values())

    # -- 2b. 名称元素 --
    query = name_part
    if not query:
        return []

    if query in _LOCAL_REVERSE_MAP:
        _add(_LOCAL_REVERSE_MAP[query], query)
    if query in _LOCAL_AMBIGUOUS_ENTRIES:
        for code, _ in _LOCAL_AMBIGUOUS_ENTRIES[query]:
            _add(code, query)
    _add_substring_matches(query, STOCK_NAME_MAP, results)

    # CJK 回退（仅在结果为空时触发）
    if _contains_cjk(query) and not results:
        # 拼音子串匹配（如 "毛台" pinyin "maotai" ⊂ "guizhoumaotai" 贵州茅台）
        try:
            from pypinyin import lazy_pinyin
            input_py = "".join(lazy_pinyin(query)).lower()
            if len(input_py) >= 3:
                for nm in set(_LOCAL_REVERSE_MAP.keys()) | set(_LOCAL_AMBIGUOUS_ENTRIES.keys()):
                    try:
                        if input_py in "".join(lazy_pinyin(nm)).lower():
                            if nm in _LOCAL_REVERSE_MAP:
                                _add(_LOCAL_REVERSE_MAP[nm], nm)
                            elif nm in _LOCAL_AMBIGUOUS_ENTRIES:
                                for code, _ in _LOCAL_AMBIGUOUS_ENTRIES[nm]:
                                    _add(code, nm)
                    except Exception:
                        continue
        except (ImportError, Exception):
            pass

        # AkShare（仅 A 股；用户明确筛选 hk/us 时跳过）
        akshare_map: Optional[Dict[str, str]] = None
        if not results and market not in ("hk", "us"):
            akshare_map = _get_akshare_name_to_code()
            if akshare_map:
                if query in akshare_map:
                    _add(akshare_map[query], query)
                _add_substring_matches(query, akshare_map, results)

        # difflib 模糊匹配 + 单字笔误兜底
        if not results and len(query) > 1:
            if akshare_map is None:
                akshare_map = _get_akshare_name_to_code()
            all_name_to_code = dict(_LOCAL_REVERSE_MAP)
            if akshare_map:
                for nm, code in akshare_map.items():
                    all_name_to_code.setdefault(nm, code)
            names = list(all_name_to_code.keys())

            cutoff = 0.8 if len(query) > 2 else 0.6
            for m in difflib.get_close_matches(query, names, n=5, cutoff=cutoff):
                _add(all_name_to_code[m], m)
            if not results:
                for m in difflib.get_close_matches(query, names, n=10, cutoff=0.5):
                    if _is_single_char_typo(query, m):
                        _add(all_name_to_code[m], m)

    # Phase 3: 排序 → 市场过滤 → 上限 5 条
    sorted_results = sorted(
        results.values(),
        key=lambda x: (_MARKET_ORDER.get(x["market"], 99), x["code"]),
    )
    if market in ("a", "hk", "us"):
        sorted_results = [r for r in sorted_results if r["market"] == market]
    return sorted_results[:5]


def _add_substring_matches(
    fragment: str,
    source_map: Dict[str, str],
    results: Dict[str, Dict[str, str]],
) -> None:
    """Scan *source_map* (code→name or name→code) for names containing *fragment*.

    Adds entries to *results* dict keyed by code.
    """
    for key, val in source_map.items():
        if not key or not val:
            continue
        # source_map can be STOCK_NAME_MAP (code→name) or akshare (name→code)
        # Detect direction: if key looks like a code, it's code→name
        if _is_code_like(key):
            code, full_name = key, str(val).strip()
        else:
            code, full_name = str(val).strip(), key

        if not full_name or not code:
            continue
        if code in results:
            continue
        if fragment in full_name:
            results[code] = {
                "code": code,
                "name": full_name,
                "market": _infer_market_from_code(code),
            }
