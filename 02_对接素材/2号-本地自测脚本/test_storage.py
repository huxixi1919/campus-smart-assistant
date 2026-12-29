# -*- coding: utf-8 -*-
import csv
import os
import shutil
import tempfile
from pathlib import Path

from src import storage


def main():
    tmp = tempfile.mkdtemp(prefix="storage_test_")
    os.environ["CAMPUS_DATA_DIR"] = tmp
    data = Path(tmp)

    # 造一个 faq.csv，覆盖 active/过期/inactive/学年不匹配/空有效期
    faq_rows = [
        ["faq_id", "question", "answer", "category", "keywords", "synonyms", "source_title", "source_url",
         "publish_date", "applicable_academic_year", "valid_until", "status", "verifier", "dept_id"],
        ["faq_001", "校园卡怎么补办？", "答案", "cat_10", "校园卡;补办", "补卡", "标题", "https://example.edu",
         "2026-09-01", "", "", "active", "7号", "dept_card"],
        ["faq_002", "过期政策问题？", "答案", "cat_10", "过期", "旧政策", "标题", "https://example.edu",
         "2026-01-01", "2026-2027", "2020-01-01", "active", "7号", "dept_card"],
        ["faq_003", "已下线问题？", "答案", "cat_10", "下线", "", "标题", "https://example.edu",
         "2026-01-01", "", "", "inactive", "7号", "dept_card"],
        ["faq_004", "旧学年问题？", "答案", "cat_10", "旧学年", "", "标题", "https://example.edu",
         "2024-01-01", "2024-2025", "", "active", "7号", "dept_card"],
    ]
    with (data / "faq.csv").open("w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(faq_rows)

    qs = storage.list_faq_by_category("cat_10")
    assert [x["question"] for x in qs] == ["校园卡怎么补办？"], qs
    assert "faq_id" not in qs[0] and "answer" not in qs[0]

    # 8 位座机/日期不掩码；学号/手机掩码
    s = storage.mask_sensitive("座机86502958，日期20270124，学号2023123456，手机13812345678")
    assert "86502958" in s
    assert "20270124" in s
    assert "2023123456" not in s
    assert "13812345678" not in s

    # append_ticket 1：含手机/学号，应掩码
    tid = storage.append_ticket({
        "session_id": "s1",
        "original_question": "我的手机号13812345678，学号2023123456，怎么办？",
        "rewritten_question": "同一问句",
        "category": "cat_10",
        "dept_id": "dept_card",
        "trigger_reason": "retrieval_miss",
    })
    assert tid and tid.startswith("T")

    # append_ticket 2：answer_given 不掩码；list 型字段自动转分号
    tid2 = storage.append_ticket({
        "session_id": "s2",
        "original_question": "图书馆电话？",
        "rewritten_question": "图书馆电话？",
        "category": "cat_03",
        "dept_id": "dept_lib",
        "trigger_reason": "user_request",
        "answer_given": "图书馆电话0754-86502958",
        "top3_ids": ["faq_001", "faq_002"],
        "top3_scores": [0.85, 0.62],
    })
    assert tid2 and tid2.startswith("T") and tid2 != tid

    assert storage.update_ticket_note(tid, "我的手机号13812345678，请回电") is True
    assert storage.update_ticket_status(tid, "assigned", "值班员A", "2026-12-16 12:00") is True

    try:
        storage.update_ticket_status(tid, "bad_status")
        raise AssertionError("非法状态应报错")
    except ValueError:
        pass

    try:
        storage.append_ticket({"session_id": "s1"})
        raise AssertionError("缺必填应报错")
    except ValueError:
        pass

    # feedback：映射缺失报错 -> 注册后成功 -> 重复拒绝
    try:
        storage.append_feedback({"session_id": "s1", "message_id": "m1", "rating": "down", "reason": "答非所问"})
        raise AssertionError("映射缺失应报错")
    except RuntimeError:
        pass

    storage.register_message_faq("s1", "m1", "faq_001")
    mid = storage.append_feedback({
        "session_id": "s1", "message_id": "m1", "rating": "down",
        "reason": "答非所问", "created_at": "2026-12-15T22:00:00",
    })
    assert mid == "m1"
    storage.register_message_faq("s1", "m2", "faq_002")
    storage.append_feedback({
       "session_id": "s1", "message_id": "m2", "rating": "down",
       "reason": "答非所问", "created_at": "2026-12-15T22:01:00",
    })
    recent = storage.list_recent_feedback("s1", limit=2)
    assert len(recent) == 2, recent
    assert recent[0]["message_id"] == "m2"
    assert recent[1]["message_id"] == "m1"
    assert "faq_id" not in recent[0]
    assert storage.list_recent_feedback("no_such_session") == []
    
    try:
        storage.append_feedback({"session_id": "s1", "message_id": "m1", "rating": "down", "reason": "答非所问"})
        raise AssertionError("重复反馈应报错")
    except ValueError:
        pass
    try:
        storage.append_ticket({
             "session_id": "s3",
             "original_question": "q",
             "rewritten_question": "q",
             "category": "cat_10",
             "dept_id": "dept_card",
             "trigger_reason": "retrieval_miss",
             "top3_ids": ["faq_001", "faq_002"],
             "top3_scores": [0.85],
        })
        raise AssertionError("top3 长度不一致应报错")
    except ValueError:
        pass


    # 检查文件确实生成、字段完整、掩码生效
    with (data / "transfer_tickets.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2, rows

    row1 = next(r for r in rows if r["ticket_id"] == tid)
    row2 = next(r for r in rows if r["ticket_id"] == tid2)

    assert row1["status"] == "assigned"
    assert "13812345678" not in row1["note"]
    assert "2023123456" not in row1["original_question"]

    # answer_given 不掩码；top3 为分号格式
    assert "0754-86502958" in row2["answer_given"]
    assert row2["top3_ids"] == "faq_001;faq_002"
    assert row2["top3_scores"] == "0.8500;0.6200"

    with (data / "feedback.csv").open(encoding="utf-8-sig") as f:
        frows = list(csv.DictReader(f))
    with (data / "feedback.csv").open(encoding="utf-8-sig") as f:
        frows = list(csv.DictReader(f))
    assert len(frows) == 2, frows
    assert frows[0]["faq_id"] == "faq_001"
    assert frows[1]["faq_id"] == "faq_002"
    assert frows[1]["message_id"] == "m2"

    print("✅ storage.py 全部自测通过")
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()