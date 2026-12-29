# -*- coding: utf-8 -*-
"""
rag.py 检索自测脚本（成员 3 本地验证用，不属于交付代码）。

用法（项目根目录）：用已装 openai 的 Python314 解释器运行本文件。

A 组：真实向量，测检索效果（强/未命中/相邻类/多类别/过期）。
B 组：注入假数据，测逻辑分支（inactive/学年过滤、embed 失败降级、
      三级取舍多类冲突、学年切换）——真实 faq.csv 里没有这些数据，只能造，
      不消耗 API 额度。

注意：A 组依赖 .env 里 LLM_MOCK=0 且配好 EMBEDDING_MODEL；
      若 LLM_MOCK=1，A 组结果会乱（假向量），属正常。
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "src"))
import rag  # noqa: E402

SEP = "=" * 68

# ---------- A 组：真实向量，测检索效果 ----------
# (说明, 问题, 预期level集合, 预期Top1的faq_id或'-')
A_CASES = [
    ("强相关-宿舍", "宿舍电费怎么充值？", {"strong"}, "faq_028"),
    ("强相关-选课", "什么时候选课？", {"strong"}, "faq_007"),
    ("强相关-图书馆", "图书逾期怎么罚？", {"strong"}, "faq_014"),
    ("强相关-校园卡", "校园卡初始密码是什么？", {"strong"}, "faq_065"),
    ("多类别-报到材料", "新生报到要带什么材料？", {"strong"}, "faq_001"),
    ("相邻类召回", "校外访问知网怎么用？", {"strong"}, "faq_018"),
    ("过期-b05食堂", "东海岸第二食堂寒假之后什么时候恢复营业？", {"expired"}, "-"),
    ("过期-b06班车", "今年国庆假期两校区班车一天有几趟？", {"expired"}, "-"),
    ("正常-食堂位置不误报过期", "学校有几个食堂、分别在哪？", {"strong"}, "faq_019"),
    ("正常-班车时长不误报过期", "那两校区班车单程大概坐多久？", {"strong"}, "faq_021"),
    ("未命中-超范围", "学校附近哪家的火锅最好吃？", {"miss", "weak"}, "-"),
]


def run_a():
    print(SEP)
    print(f"A 组 · 真实向量检索效果（阈值={rag._load_config().get('strong_threshold')}）")
    print(SEP)
    ok = 0
    for desc, query, exp_levels, exp_id in A_CASES:
        r = rag.search(query)
        top = r["top3"]
        t1 = top[0] if top else None
        got_id = t1["faq_id"] if t1 else "-"
        got_q = t1["question"] if t1 else "-"
        got_s = t1["score"] if t1 else "-"
        level_ok = r["level"] in exp_levels
        id_ok = (exp_id == "-" or got_id == exp_id)
        flag = "OK " if (level_ok and id_ok) else "!! "
        if level_ok and id_ok:
            ok += 1
        print(f"[{flag}] {desc}  问: {query}")
        print(f"      预期 level∈{sorted(exp_levels)} top1={exp_id} | 实际 level={r['level']} top1={got_id}({got_s}) {got_q}")
        print(f"      top3分数: {[x['score'] for x in top]}")
    print(f"A 组通过 {ok}/{len(A_CASES)}")
    return ok


# ---------- B 组：注入假数据，测逻辑分支（不消耗额度） ----------
def run_b():
    print()
    print(SEP)
    print("B 组 · 逻辑分支（注入假数据，不调用真实 API）")
    print(SEP)
    ok = 0
    total = 0

    today = date.today()
    ay = rag._current_academic_year(today)

    # B1: inactive 被过滤
    total += 1
    row = {"faq_id": "x1", "status": "inactive", "valid_until": "", "applicable_academic_year": ""}
    passed = rag._passes_baseline(row, today, ay)
    print(f"[{'OK ' if not passed else '!! '}] B1 inactive 应被过滤 -> passes={passed}")
    ok += (not passed)

    # B2: 已过期 valid_until 被过滤
    total += 1
    row = {"faq_id": "x2", "status": "active", "valid_until": "2020-01-01", "applicable_academic_year": ""}
    passed = rag._passes_baseline(row, today, ay)
    print(f"[{'OK ' if not passed else '!! '}] B2 已过期条目应被过滤 -> passes={passed}")
    ok += (not passed)

    # B3: 学年不匹配被过滤
    total += 1
    wrong_ay = "2020-2021" if ay != "2020-2021" else "2021-2022"
    row = {"faq_id": "x3", "status": "active", "valid_until": "", "applicable_academic_year": wrong_ay}
    passed = rag._passes_baseline(row, today, ay)
    print(f"[{'OK ' if not passed else '!! '}] B3 学年不符应被过滤（当前{ay} vs {wrong_ay}）-> passes={passed}")
    ok += (not passed)

    # B4: 学年匹配且未过期应保留
    total += 1
    row = {"faq_id": "x4", "status": "active", "valid_until": "2099-01-01", "applicable_academic_year": ay}
    passed = rag._passes_baseline(row, today, ay)
    print(f"[{'OK ' if passed else '!! '}] B4 有效条目应保留 -> passes={passed}")
    ok += passed

    # B5: 学年切换边界（9/1 换年）
    total += 1
    y = today.year
    pre = rag._current_academic_year(date(y, 8, 31))
    post = rag._current_academic_year(date(y, 9, 1))
    boundary_ok = (pre == f"{y-1}-{y}" and post == f"{y}-{y+1}")
    print(f"[{'OK ' if boundary_ok else '!! '}] B5 学年切换 8/31={pre} 9/1={post}")
    ok += boundary_ok

    # B6: embed 失败降级关键词检索
    total += 1
    orig = rag._embed
    rag._embed = lambda texts, timeout=None: None  # 强制向量失败（兼容新增 timeout 参数）
    try:
        query, pool = "校园卡充值", [r for r in rag._load_faq() if r.get("category", "").strip() == "cat_10"]
        ranked = rag._rank(query, pool)
        degrade_ok = bool(ranked) and all(0 <= s <= 1 for _, s in ranked)
        print(f"[{'OK ' if degrade_ok else '!! '}] B6 embed失败降级关键词 -> 返回{len(ranked)}条, 分数{ranked[0][1] if ranked else '-'}")
        ok += degrade_ok
    finally:
        rag._embed = orig

    # B7: 三级取舍多类冲突（同输入同算法收敛唯一类）
    total += 1
    cat, hits = rag._decide_category("校园卡初始密码")
    conflict_ok = (cat == "cat_10")
    print(f"[{'OK ' if conflict_ok else '!! '}] B7 多类冲突三级取舍 -> cat={cat} hits={hits}（应cat_10）")
    ok += conflict_ok

    # B8: 预算<1秒时不发起向量化，直接降级（新增 timeout 参数）
    total += 1
    tiny_budget_ok = (rag._embed(["测试"], timeout=0.5) is None)
    print(f"[{'OK ' if tiny_budget_ok else '!! '}] B8 预算<1秒直接降级不调embedding -> {tiny_budget_ok}")
    ok += tiny_budget_ok

    # B9: 降级路径带出 keyword 模式 + 独立阈值配置存在
    total += 1
    orig = rag._embed
    rag._embed = lambda texts, timeout=None: None
    try:
        ranked, mode = rag._rank_with_mode("校园卡充值", rag._load_faq()[:5])
        cfg = rag._load_config()
        b2_ok = (mode == "keyword" and "keyword_strong_threshold" in cfg
                 and float(cfg["keyword_strong_threshold"]) != float(cfg["strong_threshold"]))
        print(f"[{'OK ' if b2_ok else '!! '}] B9 降级模式={mode}，独立阈值={cfg.get('keyword_strong_threshold')}")
        ok += b2_ok
    finally:
        rag._embed = orig

    # B10: B1 方案B 过期优先级（注入假 ranked，不消耗 API）
    total += 1
    faq_by_id = {r["faq_id"]: r for r in rag._load_faq()}
    checks = [
        ("东海岸第二食堂寒假之后什么时候恢复营业？", "faq_019", True),
        ("今年国庆假期两校区班车一天有几趟？", "faq_021", True),
        ("学校有几个食堂、分别在哪？", "faq_019", False),
        ("那两校区班车单程大概坐多久？", "faq_022", False),
    ]
    detail = []
    b1_ok = True
    for q, top1_id, expect in checks:
        got = rag._expired_outperforms_active(q, [(faq_by_id[top1_id], 1.0)], "cat_04", today)
        detail.append(f"{got}")
        b1_ok &= (got == expect)
    print(f"[{'OK ' if b1_ok else '!! '}] B10 过期优先判定 期望[True,True,False,False] 实际{detail}")
    ok += b1_ok

    print(f"B 组通过 {ok}/{total}")
    return ok, total


if __name__ == "__main__":
    a_ok = run_a()
    b_ok, b_total = run_b()
    print()
    print(SEP)
    print(f"合计：A {a_ok}/{len(A_CASES)} + B {b_ok}/{b_total}")
    print("说明：A 组 !! 需结合语义与阈值校准判断；B 组 !! 是真逻辑问题。")
