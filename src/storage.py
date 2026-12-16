# -*- coding: utf-8 -*-
"""
src/storage.py

2 号交付：转接单、反馈写入，分类 FAQ 读取。
依据：《需求过程稿与类别边界清单 v2.3》2.2、5.1、5.6、10.1、10.2、13 章。

约定：
1. 5 号只能调用本模块读写 CSV，不得自行写 data/*.csv；
2. append_ticket 返回 ticket_id；ticket_id/created_at/status 未传时自动补，
   status 默认 pending；其余必填缺失抛 ValueError；
   top3_ids 与 top3_scores 必须成对提供或都为空，长度必须一致；
3. append_feedback 前端只传 session_id/message_id/rating/reason/created_at，
   faq_id 由 register_message_faq 的进程内映射补齐；映射不存在抛 RuntimeError；
   同一 message_id 重复提交抛 ValueError；
4. update_ticket_status 只接受 pending/assigned/replied/closed，非法抛 ValueError；
5. list_faq_by_category 只返回 [{"question": "..."}]，
   过滤 status=active、未过期、学年匹配；不返回 faq_id/answer。
6. list_recent_feedback 只读返回某会话最近反馈，供 4 号判断连续两次差评转人工；不返回 faq_id。   
"""
import csv
import logging
import os
import re
import tempfile
import threading
import uuid
from collections import OrderedDict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

_LOCK = threading.RLock()

_ROOT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_DATA_DIR = _ROOT_DIR / "data"


def _data_dir() -> Path:
    override = os.getenv("CAMPUS_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return _DEFAULT_DATA_DIR


def _tickets_csv() -> Path:
    return _data_dir() / "transfer_tickets.csv"


def _feedback_csv() -> Path:
    return _data_dir() / "feedback.csv"


def _faq_csv() -> Path:
    return _data_dir() / "faq.csv"


TICKET_FIELDS = [
    "ticket_id", "session_id", "original_question", "rewritten_question",
    "category", "dept_id", "top3_ids", "top3_scores", "answer_given",
    "trigger_reason", "created_at", "status", "assigned_to",
    "reply_due_at", "note",
]

FEEDBACK_FIELDS = [
    "session_id", "message_id", "faq_id", "rating", "reason", "created_at",
]

TICKET_REQUIRED = [
    "session_id", "original_question", "rewritten_question",
    "category", "dept_id", "trigger_reason",
]

TICKET_STATUS_ALLOWED = {"pending", "assigned", "replied", "closed"}

TRIGGER_REASONS = {
    "retrieval_miss",
    "weak_relevance",
    "consecutive_thumbsdown",
    "user_request",
    "boundary_transfer",
    "output_audit_failed",
}

# 进程内 message_id -> faq_id 映射，键 "session_id:message_id"
# 用 OrderedDict 实现简单 LRU，防止长期运行内存无限上涨
_MSG_FAQ_MAP: "OrderedDict[str, str]" = OrderedDict()
_MSG_FAQ_MAP_MAX = 10000


def register_message_faq(session_id: str, message_id: str, faq_id: str) -> None:
    """
    4 号在 handle_user_query 返回前调用，登记本轮 message_id 对应的 faq_id。
    即使本轮没有 FAQ 引用（faq_id 为空串）也要登记，避免反馈时误报“会话已过期”。
    """
    sid = (session_id or "").strip()
    mid = (message_id or "").strip()
    if not sid or not mid:
        raise ValueError("register_message_faq 需要 session_id 和 message_id")
    key = f"{sid}:{mid}"
    with _LOCK:
        if key in _MSG_FAQ_MAP:
            _MSG_FAQ_MAP.move_to_end(key)
        _MSG_FAQ_MAP[key] = (faq_id or "").strip()
        while len(_MSG_FAQ_MAP) > _MSG_FAQ_MAP_MAX:
            _MSG_FAQ_MAP.popitem(last=False)


def _lookup_faq_id(session_id: str, message_id: str) -> Optional[str]:
    key = f"{session_id}:{message_id}"
    with _LOCK:
        if key not in _MSG_FAQ_MAP:
            return None
        _MSG_FAQ_MAP.move_to_end(key)
        return _MSG_FAQ_MAP[key]


def _mask_digits(s: str) -> str:
    """保留首尾各 2 位，其余用 * 替换。"""
    if len(s) <= 4:
        return "*" * len(s)
    return s[:2] + "*" * (len(s) - 4) + s[-2:]


def mask_sensitive(text: str) -> str:
    """
    对身份证号、手机号、学号做掩码：保留首尾各 2 位，其余用 * 替换。
    注意：8 位座机/日期不掩码；学号按上下文或 10-12 位非 0 开头数字处理。
    """
    if not isinstance(text, str) or not text:
        return text or ""

    text = re.sub(
        r"(?<!\d)\d{17}[\dXx](?!\d)",
        lambda m: _mask_digits(m.group(0)),
        text,
    )

    text = re.sub(
        r"(?<!\d)1[3-9]\d{9}(?!\d)",
        lambda m: _mask_digits(m.group(0)),
        text,
    )

    text = re.sub(
        r"((?:学号|学籍号|考生号|工号)\s*[:：]?\s*)(\d{6,15})",
        lambda m: m.group(1) + _mask_digits(m.group(2)),
        text,
    )

    text = re.sub(
        r"(?<!\d)[1-9]\d{9,11}(?!\d)",
        lambda m: _mask_digits(m.group(0)),
        text,
    )
    return text


def _csv_safe(value: Any) -> str:
    """转为字符串并防 CSV 公式注入。"""
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@"):
        return "'" + s
    return s


def _ensure_dir() -> None:
    _data_dir().mkdir(parents=True, exist_ok=True)


def _append_row(path: Path, fieldnames: List[str], row: Dict[str, Any]) -> None:
    _ensure_dir()
    with _LOCK:
        write_header = (not path.exists()) or path.stat().st_size == 0
        with path.open("a", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            writer.writerow({k: _csv_safe(row.get(k, "")) for k in fieldnames})


def _read_rows(path: Path) -> List[Dict[str, str]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _atomic_write_rows(path: Path, fieldnames: List[str], rows: List[Dict[str, Any]]) -> None:
    _ensure_dir()
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    os.close(tmp_fd)
    try:
        with open(tmp_name, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: _csv_safe(row.get(k, "")) for k in fieldnames})
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_list_field(key: str, value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raw = str(value).strip()
        if not raw:
            return ""
        items = [x.strip() for x in raw.split(";") if x.strip()]

    if key == "top3_scores":
        formatted = []
        for v in items:
            try:
                formatted.append(f"{float(v):.4f}")
            except (TypeError, ValueError):
                formatted.append(str(v).strip())
        return ";".join(x for x in formatted if x)
    return ";".join(str(x).strip() for x in items if str(x).strip())


def append_ticket(ticket: dict) -> str:
    """
    写入转接单，返回 ticket_id。
    必填：session_id, original_question, rewritten_question,
          category, dept_id, trigger_reason
    ticket_id / created_at / status 未传自动补，status 默认 pending。
    top3_ids 与 top3_scores 必须成对提供或都为空，且长度一致。
    """
    if not isinstance(ticket, dict):
        raise ValueError("ticket 必须是 dict")

    data = dict(ticket)
    for k in TICKET_REQUIRED:
        if not str(data.get(k, "") or "").strip():
            raise ValueError(f"ticket 缺少必填字段: {k}")

    trigger_reason = str(data.get("trigger_reason", "")).strip()
    if trigger_reason not in TRIGGER_REASONS:
        raise ValueError(f"非法 trigger_reason: {trigger_reason}")

    if not data.get("ticket_id"):
        data["ticket_id"] = "T" + datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:4]
    if not data.get("created_at"):
        data["created_at"] = datetime.now().isoformat(timespec="seconds")
    if not data.get("status"):
        data["status"] = "pending"
    if data["status"] not in TICKET_STATUS_ALLOWED:
        raise ValueError(f"非法 ticket status: {data['status']}")

    # 列表型字段兼容 + 长度一致性校验
    ids_str = _normalize_list_field("top3_ids", data.get("top3_ids", ""))
    scores_str = _normalize_list_field("top3_scores", data.get("top3_scores", ""))
    ids_list = [x for x in ids_str.split(";") if x]
    scores_list = [x for x in scores_str.split(";") if x]
    if ids_list or scores_list:
        if len(ids_list) != len(scores_list):
            raise ValueError(
                f"top3_ids 与 top3_scores 长度不一致: {len(ids_list)} != {len(scores_list)}"
            )
    data["top3_ids"] = ids_str
    data["top3_scores"] = scores_str

    # 仅对要求字段做掩码；answer_given 不掩码，避免破坏官方电话/日期
    for k in ("original_question", "rewritten_question", "note"):
        if k in data:
            data[k] = mask_sensitive(str(data.get(k, "")))

    row = {k: data.get(k, "") for k in TICKET_FIELDS}
    _append_row(_tickets_csv(), TICKET_FIELDS, row)
    logger.info("ticket_appended ticket_id=%s status=%s", row["ticket_id"], row["status"])
    return str(row["ticket_id"])


def append_feedback(feedback: dict) -> str:
    """
    写入反馈，返回 message_id。
    前端只传 5 项：session_id, message_id, rating, reason, created_at。
    faq_id 由进程内映射补齐；映射不存在抛 RuntimeError；重复 message_id 抛 ValueError。
    """
    if not isinstance(feedback, dict):
        raise ValueError("feedback 必须是 dict")

    sid = str(feedback.get("session_id", "") or "").strip()
    mid = str(feedback.get("message_id", "") or "").strip()
    rating = str(feedback.get("rating", "") or "").strip()
    reason = str(feedback.get("reason", "") or "").strip()
    created_at = str(feedback.get("created_at", "") or "").strip()

    if not sid or not mid:
        raise ValueError("feedback 缺少 session_id 或 message_id")
    if not rating:
        raise ValueError("feedback 缺少 rating")

    faq_id = _lookup_faq_id(sid, mid)
    if faq_id is None:
        raise RuntimeError("会话已过期，请重新提问")

    path = _feedback_csv()
    with _LOCK:
        rows = _read_rows(path)
        for r in rows:
            if str(r.get("message_id", "")).strip() == mid:
                raise ValueError("duplicate_feedback")

        if not created_at:
            created_at = datetime.now().isoformat(timespec="seconds")

        row = {
            "session_id": sid,
            "message_id": mid,
            "faq_id": faq_id,
            "rating": rating,
            "reason": mask_sensitive(reason),
            "created_at": created_at,
        }
        _append_row(path, FEEDBACK_FIELDS, row)

    logger.info("feedback_appended message_id=%s rating=%s", mid, rating)
    return mid


def update_ticket_note(ticket_id: str, note: str) -> bool:
    """更新转接单 note；ticket_id 不存在返回 False。"""
    tid = str(ticket_id or "").strip()
    if not tid:
        raise ValueError("ticket_id 不能为空")

    path = _tickets_csv()
    safe_note = mask_sensitive(str(note or ""))

    with _LOCK:
        rows = _read_rows(path)
        if not rows:
            return False
        found = False
        for r in rows:
            if str(r.get("ticket_id", "")).strip() == tid:
                r["note"] = safe_note
                found = True
                break
        if not found:
            return False
        _atomic_write_rows(path, TICKET_FIELDS, rows)

    logger.info("ticket_note_updated ticket_id=%s", tid)
    return True


def update_ticket_status(
    ticket_id: str,
    status: str,
    assigned_to: str = "",
    reply_due_at: str = "",
) -> bool:
    """
    更新转接单状态。status 只能 pending/assigned/replied/closed。
    assigned_to / reply_due_at 非空时更新，空则保留原值。
    """
    tid = str(ticket_id or "").strip()
    st = str(status or "").strip()
    if not tid:
        raise ValueError("ticket_id 不能为空")
    if st not in TICKET_STATUS_ALLOWED:
        raise ValueError(f"非法 ticket status: {st}")

    path = _tickets_csv()
    with _LOCK:
        rows = _read_rows(path)
        if not rows:
            return False
        found = False
        for r in rows:
            if str(r.get("ticket_id", "")).strip() == tid:
                r["status"] = st
                if assigned_to:
                    r["assigned_to"] = mask_sensitive(str(assigned_to))
                if reply_due_at:
                    r["reply_due_at"] = str(reply_due_at)
                found = True
                break
        if not found:
            return False
        _atomic_write_rows(path, TICKET_FIELDS, rows)

    logger.info("ticket_status_updated ticket_id=%s status=%s", tid, st)
    return True


def current_academic_year(today: Optional[date] = None) -> str:
    """9 月 1 日起进入新学年，8 月 31 日（含）前仍属上一学年。"""
    d = today or date.today()
    if (d.month, d.day) >= (9, 1):
        return f"{d.year}-{d.year + 1}"
    return f"{d.year - 1}-{d.year}"


def _parse_date(value: str) -> Optional[date]:
    s = (value or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def list_faq_by_category(category_id: str) -> List[Dict[str, str]]:
    """
    返回该类别下 status=active、未过期、学年匹配的 FAQ 标准问法。
    每项仅含 {"question": "..."}，不返回 faq_id / answer。
    文件不存在或为空返回 []。
    """
    cid = str(category_id or "").strip()
    if not cid:
        return []

    path = _faq_csv()
    if not path.exists() or path.stat().st_size == 0:
        return []

    today = date.today()
    cur_year = current_academic_year(today)
    result: List[Dict[str, str]] = []
    seen = set()

    try:
        with path.open("r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if str(row.get("category", "")).strip() != cid:
                    continue
                if str(row.get("status", "")).strip() != "active":
                    continue
                valid_until = _parse_date(row.get("valid_until", ""))
                if valid_until is not None and valid_until < today:
                    continue
                year_val = str(row.get("applicable_academic_year", "")).strip()
                if year_val and year_val != cur_year:
                    continue
                q = str(row.get("question", "") or "").strip()
                if q and q not in seen:
                    seen.add(q)
                    result.append({"question": q})
    except Exception as err:
        logger.warning(
            "list_faq_by_category_error category_id=%s err_cls=%s",
            cid, type(err).__name__,
        )
        return []

    return result


def list_recent_feedback(session_id: str, limit: int = 2) -> List[Dict[str, str]]:
    """
    读取某会话最近 limit 条反馈，按写入时间倒序（最新在前）。
    供 4 号在 handle_user_query 开头判断“连续两次差评且原因为答非所问”。
    只读；文件不存在或为空返回 []。
    每项返回：session_id / message_id / rating / reason / created_at。
    不返回 faq_id，避免内部编码扩散。
    """
    sid = str(session_id or "").strip()
    if not sid:
        return []

    try:
        limit_val = int(limit)
    except (TypeError, ValueError):
        limit_val = 2
    if limit_val <= 0:
        return []

    path = _feedback_csv()
    if not path.exists() or path.stat().st_size == 0:
        return []

    with _LOCK:
        rows = _read_rows(path)

    session_rows = [
        r for r in rows
        if str(r.get("session_id", "")).strip() == sid
    ]
    if not session_rows:
        return []

    # 文件是追加写的，后写的更新；先按 created_at 倒序，再按原行逆序兜底
    indexed = list(enumerate(session_rows))
    indexed.sort(
        key=lambda item: (
            str(item[1].get("created_at", "")).strip(),
            item[0],
        ),
        reverse=True,
    )

    result: List[Dict[str, str]] = []
    for _, r in indexed[:limit_val]:
        result.append({
            "session_id": str(r.get("session_id", "")).strip(),
            "message_id": str(r.get("message_id", "")).strip(),
            "rating": str(r.get("rating", "")).strip(),
            "reason": str(r.get("reason", "")).strip(),
            "created_at": str(r.get("created_at", "")).strip(),
        })
    return result    
