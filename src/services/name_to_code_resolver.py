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


# 市场后缀 → market 代码
_MARKET_SUFFIX_TO_MARKET: Dict[str, str] = {
    "港股": "hk", "H股": "hk",
    "美股": "us",
    "A股": "a",
}
# 按长度降序排列（长后缀优先匹配）
_MARKET_SUFFIXES_SORTED: List[str] = sorted(
    _MARKET_SUFFIX_TO_MARKET.keys(), key=len, reverse=True,
)


def _strip_market_suffix(name: str) -> Tuple[str, Optional[str]]:
    """从名称末尾剥离市场后缀，返回 (base_name, market)。

    Examples:
        "阿里港股" → ("阿里", "hk")
        "腾讯美股" → ("腾讯", "us")
        "贵州茅台" → ("贵州茅台", None)
    """
    for suffix in _MARKET_SUFFIXES_SORTED:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)], _MARKET_SUFFIX_TO_MARKET[suffix]
    return name, None


def _strip_market_prefix(name: str) -> Tuple[str, Optional[str]]:
    """从名称开头剥离市场前缀，返回 (base_name, market)。

    Examples:
        "港股阿里" → ("阿里", "hk")
        "美股腾讯" → ("腾讯", "us")
        "贵州茅台" → ("贵州茅台", None)
    """
    for prefix in _MARKET_SUFFIXES_SORTED:
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix):], _MARKET_SUFFIX_TO_MARKET[prefix]
    return name, None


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
    """
    Resolve stock name to a list of candidate codes.

    Unlike ``resolve_name_to_code`` which returns a single code or None,
    this function returns **all** matching candidates (up to 5), sorted by
    market: A 股 → 港股 → 美股. Within the same market, ordered by code.

    The input may include a market suffix (e.g. "阿里港股") which filters
    results to that market only.

    Args:
        name: Stock name or code string. May include a market suffix
              to filter results (e.g. "阿里港股").

    Returns:
        List of dicts with keys ``"code"``, ``"name"``, ``"market"``.
        Up to 5 entries, sorted A股 → 港股 → 美股.
    """
    if not name or not isinstance(name, str):
        return []
    s = name.strip()
    if not s:
        return []

    # 0. Strip market suffix/prefix (e.g. "阿里港股" or "港股阿里")
    base_name, market = _strip_market_suffix(s)
    if market is None:
        base_name, market = _strip_market_prefix(s)

    results: Dict[str, Dict[str, str]] = {}  # code → entry, for dedup

    # 1. Code-like input → single result
    if _is_code_like(s):
        normalized = _normalize_code(s)
        if normalized:
            mkt = _infer_market_from_code(normalized)
            results[normalized] = {"code": normalized, "name": normalized, "market": mkt}
            return list(results.values())

    # 1b. Market-stripped base is code-like (e.g. "600519A股", "美股BABA")
    if market and _is_code_like(base_name):
        normalized = _normalize_code(base_name)
        if normalized:
            # Market is inferred from the code, not from the user hint.
            # The user hint is used for filtering below (step 6), allowing
            # "美股600519" to correctly return [] since 600519 is an A-share.
            results[normalized] = {
                "code": normalized, "name": normalized,
                "market": _infer_market_from_code(normalized),
            }

    # 2. Exact name match in local unique-name map
    if base_name in _LOCAL_REVERSE_MAP:
        code = _LOCAL_REVERSE_MAP[base_name]
        results[code] = {"code": code, "name": base_name, "market": _infer_market_from_code(code)}

    # 3. Ambiguous names — collect all codes
    if base_name in _LOCAL_AMBIGUOUS_ENTRIES:
        for code, mkt in _LOCAL_AMBIGUOUS_ENTRIES[base_name]:
            if code not in results:
                results[code] = {"code": code, "name": base_name, "market": mkt}

    # 4. Substring matches from STOCK_NAME_MAP
    _add_substring_matches(base_name, STOCK_NAME_MAP, results)

    # 5. AkShare fallback: only when local results are empty AND the user
    #    hasn't filtered to a non-A-share market (AkShare only provides A-shares).
    if _contains_cjk(base_name) and not results and market != "hk" and market != "us":
        akshare_map = _get_akshare_name_to_code()
        if akshare_map:
            if base_name in akshare_map:
                code = akshare_map[base_name]
                if code not in results:
                    results[code] = {
                        "code": code, "name": base_name,
                        "market": _infer_market_from_code(code),
                    }
            _add_substring_matches(base_name, akshare_map, results)

    # Sort: A股 → 港股 → 美股, then by code
    sorted_results = sorted(
        results.values(),
        key=lambda x: (_MARKET_ORDER.get(x["market"], 99), x["code"]),
    )

    # Market suffix filter
    if market and market in ("a", "hk", "us"):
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
