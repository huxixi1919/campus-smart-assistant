# -*- coding: utf-8 -*-
import os
import sys
import time
import io

from dotenv import load_dotenv

load_dotenv()  # 读运行目录下的 .env（只在本地）
os.environ["LLM_MOCK"] = "0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import tools  # noqa: E402

CASES = [
    ("选课", "什么时候选课？"),
    ("成绩复核", "成绩复核怎么申请？"),
]

out = io.StringIO()
for name, q in CASES:
    t0 = time.monotonic()
    r = tools.handle_user_query(q, "sess-real-3", [])
    cost = time.monotonic() - t0
    out.write(f"[{name}] {q} -> {r['action']} ({cost:.2f}s) err={r['error_type']} reason={r['reason']}\n")
    out.write("  answer: " + r["answer_text"].replace("\n", " ")[:120] + "\n")
    out.write("  sources: " + str([s["source_title"] for s in r["source_list"]]) + "\n\n")

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "real3_out.txt"), "w", encoding="utf-8") as f:
    f.write(out.getvalue())
print("done")
