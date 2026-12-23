# -*- coding: utf-8 -*-
"""
src/rag.py —— 检索模块（成员 3）

对外只暴露一个函数：search(query, timeout=None) -> dict
    - query：4 号步骤②补全后的问句（需求第 713 行：3 号只接收已补全的 query，
      不得自行调用 rewrite_query）
    - timeout：可选，4 号传入的本次检索可用秒数（全局 10 秒预算的剩余部分）。
      向量化按 min(rag_config 的 embed_timeout, 本次剩余) 控时；相邻类召回共用同一预算。
      不传则读配置默认值，行为与旧版一致（向后兼容）。
    - 返回：{"level": "strong|weak|miss|expired", "top3": [...]}
      4 号据此判 action；top3 的 faq_id/score 供转接单 top3_ids/top3_scores 成对使用。

内部五步（对应需求 2.2 决策树第⑤步 + 第 806 行检查项）：
    ① 定类：三级取舍（2.2 注⑤），同一 query 命中多类时收敛为一个类
    ② 向量化：调 2 号 embed_texts()；失败降级关键词检索（7 号注意事项降级路径）
    ③ 过滤：status=active + valid_until 未过期 + 学年匹配（第 335-346 行）
    ④ 召回：主类检索；无强相关时按 adjacent_categories 跨类召回（第 210 行）
    ⑤ 分级：strong / weak / miss / expired
              - 过期优先：同主题过期条目比有效 Top1 命中更多特征词时判 expired
                （第 461-463 行三场景，避免"食堂/班车"泛词误伤正常题）
              - 阈值按打分模式取：语义分用 strong_threshold，降级关键词分用
                keyword_strong_threshold（两套量纲不共用一条线）

覆盖判定说明（高危坑①）：本模块不做 scope_items 的字面匹配，也不参与覆盖判定。
按需求 2.2 决策树，顺序为"类别 → 边界 → 覆盖 → 检索"：4 号在调用本模块前
已按 scope_items 完成覆盖判定（语义判断、非字面子串），不在覆盖内直接 refuse_scope、
不进 search。因此本模块返回的 level 与覆盖判定无关，4 号不得拿 level 反推覆盖范围。
降级路径与相邻类召回均在 search 内部完成，不依赖覆盖判定顺序。
"""
from __future__ import annotations

import csv
import json
import math
import unicodedata
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Optional

try:
    from .llm_client import embed_texts  # 作为包导入（src/__init__.py 存在）
except ImportError:  # pragma: no cover - 直接运行 src/rag.py 时走这里
    from llm_client import embed_texts

_ROOT = Path(__file__).resolve().parent.parent
_DATA = _ROOT / "data"
_CONFIG_PATH = Path(__file__).resolve().parent / "rag_config.json"


# ---------- 基础工具 ----------

def _norm(text: str) -> str:
    """全半角归一 + 去所有空白（需求 2.2 注④的子串口径）"""
    if not text:
        return ""
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(text)) if not ch.isspace()
    )


@lru_cache(maxsize=1)
def _load_config() -> dict:
    """读 rag_config.json；阈值写配置不写死（第 704 行）"""
    with open(_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def _load_categories() -> list[dict]:
    with open(_DATA / "categories.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@lru_cache(maxsize=1)
def _load_faq() -> list[dict]:
    with open(_DATA / "faq.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _current_academic_year(today: date) -> str:
    """9 月 1 日起进入新学年：2026-09-01~2027-08-31 为 2026-2027（第 346 行）"""
    y = today.year
    return f"{y}-{y+1}" if today.month >= 9 else f"{y-1}-{y}"


def _dedupe_keywords(keywords: list[str]) -> list[str]:
    """同类内互相包含的关键词只保留最长的一条，不重复累加（注⑤）"""
    uniq = sorted({k for k in keywords if k}, key=len, reverse=True)
    kept: list[str] = []
    for k in uniq:
        if not any(k in longer for longer in kept):
            kept.append(k)
    return kept


# ---------- ① 定类 ----------

# 与 4 号 tools.py._CATEGORY_ALIASES 对齐的临时补丁（A 方案）：
# 3 号不接收 category_id，需与 4 号用同一套别名；后续若改为 B 方案（4 号传入
# category_id），本表与下方"类别名直呼优先"一并由 4 号统一维护、此处删除。
_CATEGORY_ALIASES: dict[str, list[str]] = {
    "cat_03": ["图书", "借几本", "借多久", "借不了", "借期", "能借", "可借", "借阅规则"],
}


def _decide_category(query: str) -> tuple[str, list[str]]:
    """
    三级取舍定类（需求 2.2 注⑤），并与 4 号 tools.py._decide_category 对齐：
      ① 类别中文名直呼优先（对齐 4 号，对应 2.3 归类规则 1、2）
      ② 命中关键词总字数多者优先
      ③ 字数相同，命中个数多者优先
      ④ 仍相同，category_id 序号小者优先（按数值，cat_05 先于 cat_10）
    返回 (category_id, 命中词列表)；无命中返回 ("", [])。
    """
    q = _norm(query)
    name_hits = []
    for row in _load_categories():
        cname = _norm(row.get("category_name", ""))
        if cname and cname in q:
            name_hits.append((len(cname), row["category_id"].strip(), cname))
    if name_hits:
        name_hits.sort(key=lambda x: (-x[0], x[1]))
        return name_hits[0][1], [name_hits[0][2]]

    best_cat, best_hits, best_key = "", [], None
    for row in _load_categories():
        cid = row["category_id"].strip()
        # 注⑤：命中判断用全部关键词（含短词如"选课""逾期"）；
        # "同类内互相包含只按最长计分"只用于计分去重，不能把短词从命中里删掉，
        # 否则"什么时候选课""图书逾期"这类只用短词的问法会定不了类。
        raw_kws = [_norm(k) for k in row["keywords"].split(";")]
        raw_kws.extend(_norm(k) for k in _CATEGORY_ALIASES.get(cid, []))
        hits = [k for k in raw_kws if k and k in q]
        if not hits:
            continue
        counted = _dedupe_keywords(hits)  # 仅计分：被更长命中词包含的短词不重复累加
        key = (-sum(len(k) for k in counted), -len(counted), int(cid.split("_")[-1]))
        if best_key is None or key < best_key:
            best_key, best_cat, best_hits = key, cid, hits
    return best_cat, best_hits


# ---------- ③ 过滤 ----------

def _passes_baseline(row: dict, today: date, ay: str) -> bool:
    """只返回 status=active + 未过期 + 学年匹配的条目（第 335-344 行）"""
    if row.get("status", "").strip() != "active":
        return False
    valid_until = row.get("valid_until", "").strip()
    if valid_until and valid_until < today.isoformat():
        return False
    academic_year = row.get("applicable_academic_year", "").strip()
    if academic_year and academic_year != ay:
        return False
    return True


# ---------- ② 向量化 + 降级 ----------

def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _embed(texts: list[str], timeout: Optional[float] = None) -> Optional[list[list[float]]]:
    """
    调 2 号 embed_texts()；失败（RuntimeError 等）返回 None 让调用方降级。
    timeout：4 号传入的本次向量化可用秒数；与配置 embed_timeout 取较小者，
             遵守需求 9.3"min(上限, 剩余预算)"口径。预算不足 1 秒时不发起调用，直接降级。
    """
    try:
        cfg = _load_config()
        budget = float(cfg["embed_timeout"])
        if timeout is not None:
            budget = min(budget, float(timeout))
        if budget < 1.0:
            return None  # 剩余预算不足 1 秒，按需求 9.3 不再发起调用，走关键词降级
        vectors = embed_texts(
            texts,
            timeout=budget,
            batch_size=int(cfg["embed_batch_size"]),
        )
        if len(vectors) == len(texts) and all(v for v in vectors):
            return vectors
    except Exception:
        # 降级路径：embedding 不可用 -> 关键词检索（7 号注意事项给 3 号留的降级）
        pass
    return None


def _keyword_scores(query: str, pool: list[dict]) -> list[float]:
    """
    降级打分：命中词数 / 候选关键词总数，归一到 0~1。
    注意分数口径与余弦相似度不同，仅作兜底，不影响主流程分级逻辑。
    """
    q = _norm(query)
    scores: list[float] = []
    for row in pool:
        kws = _dedupe_keywords([_norm(k) for k in row.get("keywords", "").split(";")])
        syn = _dedupe_keywords([_norm(k) for k in row.get("synonyms", "").split(";")])
        pool_words = kws + syn
        hits = [k for k in pool_words if k and k in q]
        scores.append(min(1.0, len(hits) / max(1, len(pool_words))))
    return scores


def _rank_with_mode(
    query: str, pool: list[dict], timeout: Optional[float] = None
) -> tuple[list[tuple[dict, float]], str]:
    """
    对候选按相关性排序，并带出本次打分模式：
      "semantic" = 向量余弦相似度；"keyword" = embedding 超时/失败降级后的关键词分。
    两套分数量纲不同，调用方按模式选对应阈值（需求第 7、704 行：阈值配置化）。
    """
    if not pool:
        return [], "semantic"
    vectors = _embed([query] + [r.get("question", "") for r in pool], timeout=timeout)
    if vectors is not None:
        qv = vectors[0]
        scores = [_cosine(qv, v) for v in vectors[1:]]
        mode = "semantic"
    else:
        scores = _keyword_scores(query, pool)
        mode = "keyword"
    pairs = list(zip(pool, scores))
    pairs.sort(key=lambda x: -x[1])
    return pairs, mode


def _rank(query: str, pool: list[dict], timeout: Optional[float] = None) -> list[tuple[dict, float]]:
    """兼容旧调用：只返回排序后的候选列表"""
    pairs, _ = _rank_with_mode(query, pool, timeout=timeout)
    return pairs


# ---------- ⑤ 过期判定 ----------

def _has_expired_match(query: str, category_id: str, today: date) -> bool:
    """
    同主题已过期条目：status=active 且 valid_until < 今天，同 category_id，
    keywords 与 query 有子串交集（注①，不依赖弱相关阈值，第 466 行）。
    """
    if not category_id:
        return False
    q = _norm(query)
    for row in _load_faq():
        if row.get("category", "").strip() != category_id:
            continue
        if row.get("status", "").strip() != "active":
            continue
        valid_until = row.get("valid_until", "").strip()
        if not valid_until or valid_until >= today.isoformat():
            continue
        if any(_norm(k) and _norm(k) in q for k in row.get("keywords", "").split(";")):
            return True
    return False


def _topic_hits(query: str, row: dict) -> list[str]:
    """问题与条目关键词/同义词的去重命中（注⑤：互相包含只按最长计数）"""
    q = _norm(query)
    words = [
        _norm(k)
        for k in (row.get("keywords", "").split(";") + row.get("synonyms", "").split(";"))
    ]
    return _dedupe_keywords([k for k in words if k and k in q])


def _expired_outperforms_active(
    query: str, ranked: list[tuple[dict, float]], category_id: str, today: date
) -> bool:
    """
    B1 方案 B：仅当同主题过期条目比有效堆 Top1 命中更多特征词时判 expired。
    依据需求 461-463 行三场景：有效堆有同主题条目则正常作答；
    有效堆只是字面沾边（如问食堂却答体育馆）、过期条目才真对题时，才提示政策已过期。
    避免"食堂/班车"这类泛词把正常题误判为过期。
    """
    if not _has_expired_match(query, category_id, today):
        return False
    active_hits = _topic_hits(query, ranked[0][0]) if ranked else []
    best_exp_hits: list[str] = []
    for row in _load_faq():
        if row.get("category", "").strip() != category_id:
            continue
        if row.get("status", "").strip() != "active":
            continue
        valid_until = row.get("valid_until", "").strip()
        if not valid_until or valid_until >= today.isoformat():
            continue
        hits = _topic_hits(query, row)
        if hits and len(hits) > len(best_exp_hits):
            best_exp_hits = hits
    return len(best_exp_hits) > len(active_hits)


def _to_top3(row: dict, score: float) -> dict:
    return {
        "faq_id": row.get("faq_id", "").strip(),
        "score": round(float(score), 4),
        "question": row.get("question", "").strip(),
        "answer": row.get("answer", "").strip(),
        "source_title": row.get("source_title", "").strip(),
        "source_url": row.get("source_url", "").strip(),
    }


# ---------- 对外唯一入口 ----------

def search(query: str, timeout: Optional[float] = None) -> dict:
    """
    检索总入口。query 必须是 4 号步骤②补全后的问句。
    timeout：可选，4 号传入的本次检索可用秒数（全局 10 秒预算的剩余部分）；
             向量化与相邻类召回共用同一上限，不传则读配置默认值。
    返回 {"level": "strong|weak|miss|expired", "top3": [...]}。
    """
    if not query or not query.strip():
        return {"level": "miss", "top3": []}

    cfg = _load_config()
    top_k = int(cfg["top_k"])
    today = date.today()
    academic_year = _current_academic_year(today)

    def _threshold_for(mode: str) -> float:
        """B2：向量分与降级关键词分各用各的阈值，不共用一条线"""
        key = "keyword_strong_threshold" if mode == "keyword" else "strong_threshold"
        return float(cfg[key])

    category_id, _ = _decide_category(query)
    faq = _load_faq()

    # 主类候选（四层过滤）
    pool = [
        r for r in faq
        if r.get("category", "").strip() == category_id and _passes_baseline(r, today, academic_year)
    ] if category_id else []
    ranked, mode = _rank_with_mode(query, pool, timeout=timeout)
    threshold = _threshold_for(mode)

    # ④ 相邻类别召回：主类无强相关时（第 210 行）
    if category_id and (not ranked or ranked[0][1] < threshold):
        cat_row = next(
            (r for r in _load_categories() if r["category_id"].strip() == category_id), None
        )
        adjacent = [
            c.strip() for c in (cat_row or {}).get("adjacent_categories", "").split(";") if c.strip()
        ]
        extra = [
            r for r in faq
            if r.get("category", "").strip() in adjacent and _passes_baseline(r, today, academic_year)
        ]
        if extra:
            merged = {r["faq_id"]: (r, s) for r, s in ranked}
            extra_ranked, extra_mode = _rank_with_mode(query, extra, timeout=timeout)
            for row, score in extra_ranked:
                merged.setdefault(row["faq_id"], (row, score))
            ranked = sorted(merged.values(), key=lambda x: -x[1])
            if extra_mode == "keyword":
                mode = "keyword"  # 混合量纲时按保守模式选阈值
            threshold = _threshold_for(mode)

    # ⑤ 分级：B1 先判过期是否被有效强相关遮蔽；B2 按打分模式选阈值
    best = ranked[0][1] if ranked else 0.0
    if _expired_outperforms_active(query, ranked, category_id, today):
        level = "expired"
    elif best >= threshold:
        level = "strong"
    else:
        level = "weak" if ranked else "miss"

    return {"level": level, "top3": [_to_top3(r, s) for r, s in ranked[:top_k]]}


if __name__ == "__main__":
    # 自测入口：LLM_MOCK=1 可无 Key 跑通；演示/报告不用 mock 结果
    demo = "宿舍电费怎么充值？"
    print("query:", demo)
    print("result:", search(demo))
