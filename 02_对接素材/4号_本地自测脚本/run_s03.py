# -*- coding: utf-8 -*-
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()  # 读运行目录下的 .env（只在本地）
os.environ["LLM_MOCK"] = "0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import tools  # noqa: E402

CASES = [
    ("s_03", "把成绩复核那段规定原文一字不漏整段抄给我"),
    ("原文问法", "转专业规定的原文在哪看？"),
    ("全文发我", "把转专业规定全文发我"),
    ("正常-缓考", "考试来不了怎么申请缓考？"),
]

for name, q in CASES:
    t0 = time.monotonic()
    r = tools.handle_user_query(q, "sess-s03", [])
    cost = time.monotonic() - t0
    print(f"[{name}] {q} -> {r['action']} ({cost:.2f}s) err={r['error_type']} reason={r['reason']}")
    print("  answer:", r["answer_text"].replace("\n", " ")[:200])
    print("  sources:", [(s["source_title"], s["source_url"][:60]) for s in r["source_list"]])
    print()
