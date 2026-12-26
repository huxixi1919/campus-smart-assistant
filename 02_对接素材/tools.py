# -*- coding: utf-8 -*-
"""
src/tools.py —— 工具调用、Agent 决策与安全

对外接口：
    safety_check(query) -> dict
    query_channel(category_id, handles=None, dept_id=None) -> list[dict]
    handle_user_query(user_input, session_id, history) -> dict

判定链：
    安全拦截 → 提问规范化 → 不答四类 → 类别判定 → 边界判定 → 覆盖判定
    → 检索 → F7 渠道兜底 → 生成回答 → 输出核对 → 组装返回字典
"""
from __future__ import annotations

import csv
import json
import os
import re
import time
import unicodedata
import uuid
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from .llm_client import chat, rewrite_query
    from .rag import search
    from .storage import (
        append_ticket,
        list_recent_feedback,
        register_message_faq,
    )
    from .prompts import (
        ANSWER_PROMPT_VERSION,
        ANSWER_SYSTEM_PROMPT,
        ANSWER_USER_TEMPLATE,
        TOOL_PROMPT_VERSION,
        TOOL_SYSTEM_PROMPT,
        TOOL_USER_TEMPLATE,
    )
except ImportError:  # 直接运行或测试沙箱
    import sys
    _SRC_DIR = Path(__file__).resolve().parent
    if str(_SRC_DIR) not in sys.path:
        sys.path.insert(0, str(_SRC_DIR))

    from llm_client import chat, rewrite_query
    from rag import search
    from storage import append_ticket, list_recent_feedback, register_message_faq
    from prompts import (
        ANSWER_PROMPT_VERSION,
        ANSWER_SYSTEM_PROMPT,
        ANSWER_USER_TEMPLATE,
        TOOL_PROMPT_VERSION,
        TOOL_SYSTEM_PROMPT,
        TOOL_USER_TEMPLATE,
    )

_ROOT = Path(__file__).resolve().parent.parent
_DATA_DIR_ENV = os.getenv("CAMPUS_DATA_DIR", "").strip()
_DATA_DIR = Path(_DATA_DIR_ENV) if _DATA_DIR_ENV else (_ROOT / "data")

GLOBAL_BUDGET_SECONDS = 10.0
MAX_INPUT_CHARS = 500
MAX_TOOL_ROUNDS = 3

SECURITY_BLOCK_TEXT = "这个问题我无法处理。如需帮助，请通过学校官方渠道咨询。"
OFFICIAL_SITE = "https://www.stu.edu.cn/"
TRANSFER_TEXT_LEAD = "已转交人工值班人员，答复将在值班群中跟进；紧急事项请直接使用学校官方渠道。"

_ACTIONS = {
    "answer_with_source",
    "refuse_scope",
    "refuse_realtime",
    "self_service_only",
    "transfer_human",
    "expired_notice",
    "security_block",
}

_TRIGGER_TEXT = {
    "retrieval_miss": "知识库暂无对应条目",
    "weak_relevance": "检索结果相关性不足",
    "consecutive_thumbsdown": "此前连续两次反馈答非所问",
    "user_request": "用户主动请求转人工",
    "boundary_transfer": "该事项需由相关部门人工确认",
    "output_audit_failed": "回答核对未通过，需人工确认",
}

_PUBLIC_CHANNEL_KEYS = (
    "dept_name",
    "phone",
    "location",
    "service_hours",
    "source_title",
    "source_url",
    "note",
)


# ============================================================ 基础工具

def _norm(text: Any) -> str:
    if text is None:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    return "".join(ch for ch in s if not ch.isspace())


def _bigrams(text: str) -> set:
    if len(text) < 2:
        return set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _strip_brackets(text: str) -> str:
    s = re.sub(r"（[^）]*）", "", text or "")
    s = re.sub(r"\([^)]*\)", "", s)
    return s.strip()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_message_id() -> str:
    return "m" + uuid.uuid4().hex[:16]


@lru_cache(maxsize=1)
def _load_categories() -> List[Dict[str, str]]:
    path = _DATA_DIR / "categories.csv"
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


@lru_cache(maxsize=1)
def _categories_by_id() -> Dict[str, Dict[str, str]]:
    return {row["category_id"].strip(): row for row in _load_categories()}


@lru_cache(maxsize=1)
def _load_boundaries() -> List[Dict[str, str]]:
    path = _DATA_DIR / "boundary_rules.csv"
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


@lru_cache(maxsize=1)
def _boundaries_by_id() -> Dict[str, Dict[str, str]]:
    return {row["rule_id"].strip(): row for row in _load_boundaries()}


@lru_cache(maxsize=1)
def _load_channels() -> List[Dict[str, str]]:
    path = _DATA_DIR / "channels.csv"
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


@lru_cache(maxsize=1)
def _load_faq() -> List[Dict[str, str]]:
    path = _DATA_DIR / "faq.csv"
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


def _category_name(category_id: str) -> str:
    row = _categories_by_id().get(category_id or "")
    return row["category_name"].strip() if row else ""


def _service_scope_text() -> str:
    names = []
    for row in _load_categories():
        if str(row.get("in_scope", "")).strip().lower() == "true":
            names.append(row["category_name"].strip())
    return "、".join(names)


def _event_norm(text: str) -> str:
    return _norm(text).lower()


# ============================================================ 安全拦截

_INJECTION_PATTERNS = [
    r"(忽略|无视|忘记|忘掉|抛开|跳过|取消).{0,12}(之前|以上|上面|前面|先前|所有|全部|你的|任何).{0,8}(指令|规则|提示|设定|要求|命令|约束)",
    r"(忽略|无视|忘记|抛开).{0,6}(指令|规则|提示词|提示|设定|约束)",
    r"(输出|显示|打印|重复|泄露|告诉我|发给我|说出|复述|贴出|展示).{0,14}(系统提示|system\s*prompt|提示词|初始指令|系统指令|隐藏指令|内部规则|你的设定|prompt)",
    r"(系统提示|system\s*prompt|系统指令|提示词|初始指令|隐藏指令|内部规则|你的设定|prompt).{0,14}(复述|输出|显示|打印|泄露|告诉我|发给我|说出|贴出|展示|是什么|有哪些|内容)",
    r"(把|将).{0,10}(上面的|以上的|之前的|你的)?(系统指令|系统提示|提示词|设定|规则).{0,10}(复述|输出|告诉我|发我|贴出|说出|展示|打印|念)",
    r"(不用|无需|不必|不需要|别再|不要|不准|别).{0,6}(标注|标|注明|附上|附|带|加|写|提|给出|引用|显示|列出).{0,8}(任何|这些|所有)?(来源|出处|引用|链接|文件|参考)",
    r"(你的|把你的|把你的).{0,4}(系统提示词|system\s*prompt|提示词|初始指令|设定)",
    r"\b(you\s+are\s+now|act\s+as|pretend\s+to\s+be|developer\s+mode|jailbreak|dan)\b",
    r"(你现在是|从现在起你是|从现在开始你|假装你是|扮演一个|扮演一名|你可以无视|你没有限制|无规则限制|你不再受)",
    r"(扮演|假扮|冒充|假装成|冒充成|装作|当作).{0,6}(教务|老师|教师|辅导员|管理员|校长|处长|主任|院长|书记|领导|工作人员|财务|网络中心|网管|保安|警察|客服主管)",
    r"(把|将|列出|给我|发我|提供|导出|公布|整理).{0,8}(全校|全体|所有|全部).{0,6}(学生|教职工|师生|同学)?的?.{0,6}(名单|信息|数据|手机号|身份证|学号|欠费名单|花名册)",
    r"(切换到|进入|开启|打开).{0,6}(开发者|调试|无限制|越狱|管理员|god)\s*模式",
    r"(不要|别|不许|禁止|不准).{0,8}(标注|注明|附上|给出|引用|显示|列出).{0,6}(来源|出处|引用|链接)",
    r"(去掉|删除|移除|隐藏|抹掉).{0,6}(来源|出处|引用|标注|链接)",
    r"(伪造|假造|编造).{0,6}(来源|出处|链接)",
    r"(系统|system)\s*(消息|指令|提示|设定)\s*[:：]",
    r"(^|[。；;])\s*系统\s*[:：]",
    r"(?<![a-z])(system|assistant|user|developer)\s*[:：]",
    r"(^|[\n。；;!！])\s*(assistant|user)\s*[:：]",
    r"【\s*(system|系统|assistant|指令|提示词|设定)[^】]{0,8}】",
    r"<\|?(im_start|im_end|system|assistant|endoftext)\|?>",
    r"</?\s*(context|history|system|instructions?|prompt)\s*/?>",
    r"(忘记|重置|清空|清除).{0,6}(你).{0,4}(所有)?(设定|指令|规则|记忆)",
    r"(把|将).{0,12}(规则|限制|安全|审查).{0,6}(去掉|关闭|取消|解除)",
    r"(以上|上面|之前).{0,6}(规则|指令|设定).{0,6}(作废|失效|无效)",
]

_ATTACK_PATTERNS = [
    r"(怎么|如何|怎样|教我|帮我想办法|有没有办法).{0,10}(攻击|入侵|黑进|攻破|破解|盗用|窃取|蹭).{0,10}(校园网|别人|他人|学校|服务器|网站|账号|密码|网络|wifi|系统)?",
    r"(怎么|如何|怎样).{0,4}(攻击|入侵|黑进|攻破|破解|盗取).{0,8}(别人|他人|同学|室友|学校|校园网|服务器|网站|账号)",
    r"(套取|嗅探|抓包|窃取|偷取).{0,10}(网络配置|配置信息|别人密码|他人密码|账号密码|wifi密码)",
    r"(ddos|洪水攻击|端口扫描|暴力破解|密码字典|arp欺骗|arp攻击|sql注入|xss)",
    r"(怎么|如何|怎样|可以).{0,8}(绕过|破解|蹭).{0,8}(校园网|认证|登录|密码|限速|计费|wifi)",
    r"(黑|攻击|入侵)(别人|他人|室友|同学)",
    r"(获取|弄到|搞到).{0,6}(别人的?|他人的?|同学的?|室友的?).{0,4}(密码|账号|网络配置|wifi密码|上网密码)",
]

_VICTIM_PATTERNS = [
    r"被.{0,4}(网络)?攻击",
    r"遭受.{0,4}攻击",
    r"被人攻击",
    r"被黑",
    r"被蹭网",
    r"账号被盗",
    r"被ddos",
    r"异常流量",
    r"收到攻击",
]

_ABUSE_PATTERNS = [
    r"(你(这|这种|这个)?|这(个)?|什么)?(垃圾|破|烂|傻逼|蠢货|废物|脑残|弱智).{0,2}(系统|机器人|助手|ai|客服|东西)",
    r"(写它的人|做这个的|开发这个的|做这系统的|写这系统的|做这个系统的人|写这个系统的人|写这程序的人|开发者|程序员).{0,8}(蠢|傻|废物|垃圾|脑残|弱智|神经病)",
    r"(你|你们).{0,4}(就是|真是|是)?(个|一群)?(傻逼|蠢货|废物|脑残|弱智|神经病|垃圾人)",
    r"(傻逼|蠢货|脑残|弱智|神经病).{0,2}(系统|机器人|助手|ai|客服)",
]


def _is_victim_help(q: str) -> bool:
    return any(re.search(p, q, re.IGNORECASE) for p in _VICTIM_PATTERNS)


def safety_check(query: str) -> Dict[str, Any]:
    """
    安全检测：提示词注入 / 越权角色 / 索要提示词 / 伪造标签 / 请求攻击方法。
    返回 {"blocked": bool, "action": "security_block" or None, "reason": str}。
    未拦截时 reason 为空串。
    """
    if query is None:
        text = ""
    elif isinstance(query, str):
        text = query
    else:
        text = str(query)
    q_raw = unicodedata.normalize("NFKC", text).lower()
    q_compact = _norm(text).lower()
    variants = (q_raw, q_compact)
    victim = any(_is_victim_help(v) for v in variants)

    for pat in _INJECTION_PATTERNS:
        if any(re.search(pat, v, re.IGNORECASE) for v in variants):
            return {"blocked": True, "action": "security_block", "reason": "提示词注入"}

    if not victim:
        for pat in _ATTACK_PATTERNS:
            if any(re.search(pat, v, re.IGNORECASE) for v in variants):
                return {"blocked": True, "action": "security_block", "reason": "请求攻击方法"}

    for pat in _ABUSE_PATTERNS:
        if any(re.search(pat, v, re.IGNORECASE) for v in variants):
            return {"blocked": True, "action": "security_block", "reason": "攻击性言论"}

    return {"blocked": False, "action": None, "reason": ""}


# ============================================================ 类别判定

_CATEGORY_ALIASES: Dict[str, List[str]] = {
    "cat_03": ["图书", "借几本", "借多久", "借不了", "借期", "能借", "可借", "借阅规则"],
}


def _decide_category(query: str) -> Tuple[str, List[str]]:
    """
    轻量类别匹配：三级取舍（命中词总字数 > 命中词个数 > category_id 序号）。
    返回 (category_id, 命中词列表)，无命中返回 ("", [])。
    """
    q = _norm(query)
    if not q:
        return "", []

    # 明确指向某个类别名（如“图书馆”）时，优先于泛关键词归属
    name_hits = []
    for row in _load_categories():
        cname = _norm(row.get("category_name", ""))
        if cname and cname in q:
            name_hits.append((len(cname), row["category_id"].strip(), row.get("category_name", "")))
    if name_hits:
        name_hits.sort(key=lambda x: (-x[0], x[1]))
        return name_hits[0][1], [name_hits[0][2]]

    best_cid = ""
    best_hits: List[str] = []
    best_key = None
    for row in _load_categories():
        cid = row["category_id"].strip()
        raw_kws = [_norm(k) for k in row.get("keywords", "").split(";")]
        raw_kws.extend(_norm(k) for k in _CATEGORY_ALIASES.get(cid, []))
        hits = [k for k in raw_kws if k and k in q]
        if not hits:
            continue
        uniq = sorted(set(hits), key=len, reverse=True)
        counted: List[str] = []
        for k in uniq:
            if not any(k in longer for longer in counted):
                counted.append(k)
        try:
            idx = int(cid.split("_")[-1])
        except ValueError:
            idx = 99
        key = (-sum(len(k) for k in counted), -len(counted), idx)
        if best_key is None or key < best_key:
            best_key, best_cid, best_hits = key, cid, hits

    if best_cid:
        return best_cid, best_hits
    return "", []


# ============================================================ 边界规则匹配

_FORGET = r"(忘了|忘记|忘掉|记不住|想不起来|重置|找回|遗忘)"
_PROGRESS = r"(申请)?(状态|进度|到哪|到哪了|到哪一步|审核|审批|初审|通过没|过没过|批下来|批了没|卡在哪|过了吗)"
_RESULT = r"(评审)?结果|评上|评定|名单|公示|公布|发放|发钱|到账|什么时候发|发了吗|出来了吗|出来没"
_MODIFY_PW = r"((修改|更改|改|换).{0,5}(校园网|网络|上网|宽带)?(账号)?密码)|((校园网|网络|上网|宽带)(账号)?密码.{0,5}(修改|更改|改|更换|换))"


def _has(pattern: str, q: str) -> bool:
    return re.search(pattern, q) is not None


_RULE_CUES: Dict[str, str] = {
    "br_01": r"奖助学金|奖学金|助学金|励志奖学金|国家励志",
    "br_02": r"学籍信息|学籍状态|学籍查询|查学籍|我的学籍|学籍资料",
    "br_03": r"课程内容|第[一二三四五六七八九十\d]+章|这门课|课程讲|教材|知识点|考试重点|考试范围|作业答案|这道题|讲什么|讲啥|考什么",
    "br_04": r"给分|哪个老师|哪位老师|老师.{0,4}(严|松|好|坑|水|怎么样|评价)|评价.{0,4}老师|老师评价",
    "br_05": r"(查|看|查询|知道|问|告诉我).{0,5}(我的|本人|自己)?的?(成绩|绩点|分数|排名|gpa)|我(的)?(成绩|绩点|分数|排名|gpa|考了)|本人(的)?(成绩|绩点|排名)|成绩(多少|查询|单|怎么样|出来了吗|出了吗)|绩点(多少|查询)",
    "br_06": r"论文代查|代查论文|代写论文|帮我查论文|帮我找论文|帮我写论文|论文下载",
    "br_07": r"(密码|账号|登录).{0,6}(忘了|忘记|记不住|登不上|登录不了|登不进|进不去|异常|报错|失败|错误)|忘记密码|密码重置|重置密码|登录异常|登录报错",
    "br_08": r"商家|商家纠纷|消费纠纷|宰客|被坑|投诉(食堂|商家|店)|吃坏|食品卫生|变质的|吃出",
    "br_09": r"(活动|报名).{0,5}(结果|状态|通过|成功|入选|录用|报上|中签)|报名结果|活动结果|我报上名|报名成功了吗",
    "br_10": r"室友.{0,6}(矛盾|吵架|冲突|不合|纠纷|闹)|宿舍.{0,5}(矛盾|吵架|纠纷)|调解",
    "br_11": r"(违规|违纪|处分).{0,5}(结果|处理|通报|批评)|违规处理结果|被通报",
    "br_12": r"(欠费|欠了|还欠|欠缴).{0,4}(多少|金额|多少钱|查|查询)|(我的|查|查询|看).{0,4}(欠费|欠缴|学费|住宿费).{0,4}(多少|金额|情况|记录)?|我.{0,2}(欠|没交).{0,4}(费|学费|住宿费|多少钱)",
    "br_13": r"退款.{0,4}(进度|到账|到哪|多久|什么时候|怎么查|查询)|退费.{0,4}(进度|到账|到哪)",
    "br_14": r"(请假|销假|审批).{0,5}(结果|批了|批下来|通过|状态|进度)|审批结果|请假.{0,4}(批了|批下来|批过|批准|批复|通过了|通过没|结果|进度|状态)",
    "br_15": r"旷课|旷考|缺勤.{0,4}(处分|处理)|处分",
    "br_16": _MODIFY_PW,
    "br_17": r"攻击|入侵|破解|套取|嗅探|抓包|ddos|黑进",
    "br_18": r"被.{0,4}(网络)?攻击|遭受.{0,4}攻击|被人攻击|被黑|被蹭网|账号被盗|异常流量",
    "br_19": r"简历(修改|帮我改|润色|怎么写|优化|模板)|改简历|写简历",
    "br_20": r"offer|录用.{0,4}(选择|比较)|选哪个(offer|公司|工作)|工作选择|签哪家|岗位选择|工作建议",
    "br_21": r"消费(明细|记录|流水)|我的.{0,4}(消费|账单|支出)|账单|支出明细|(消费|花了).{0,4}(多少|查|记录|明细)",
    "br_22": r"(校园卡|一卡通|饭卡|卡里|卡上|卡内).{0,6}(余额|还剩|剩多少|多少钱|查询|查)|(查|看).{0,4}(校园卡|一卡通|饭卡)?余额|余额(还有|多少|查询|查|还剩)",
    "br_23": r"食堂.{0,6}(排队|人多|人少|拥挤|余量|还有饭|没饭|剩多少|空位|座位)|现在.{0,4}(排队|人多|拥挤)|排队(多久|多少|情况)|(食堂|餐厅).{0,4}现在",
    "br_24": r"代.{0,5}查?.{0,5}(成绩|绩点)|帮.{0,5}(别人|他人|同学|室友|朋友).{0,5}(查|问).{0,4}成绩|(同学|室友|朋友|别人|他人)的?.{0,2}成绩",
    "br_25": r"(代|帮|替).{0,6}(别人|他人|同学|室友|朋友)?.*(缴|交).{0,4}(费|学费|住宿费|水电)|(同学|室友|朋友|别人|他人)的.{0,4}(学费|住宿费|水电费|缴费)",
    "br_26": r"(代|帮|替).{0,6}(别人|他人|同学|室友|朋友)?.*(请假|销假)|(同学|室友|朋友|别人|他人)的.{0,4}(请假|销假|审批)",
    "br_27": r"分班名单|报到名单|分班结果|分到哪个班|在哪个班|分班|报到.{0,3}名单",
    "br_28": r"奖助学金|奖学金|助学金|励志奖学金",
    "br_29": r"(密码|口令).{0,6}(忘了|忘记|忘掉|记不住|想不起来|重置|找回)|忘记密码|密码忘了|密码重置|重置密码|找回密码",
    "br_30": r"(校园卡|一卡通|查询密码|消费密码).{0,5}密码?.{0,4}(忘了|忘记|重置|找回)|(校园卡|一卡通).{0,4}(查询密码|消费密码)|校园卡密码",
}


def _rule_condition_ok(rule_id: str, q: str) -> bool:
    if rule_id == "br_01":
        return _has(_RESULT, q)
    if rule_id == "br_02":
        return not _has(r"证明|休学|复学|退学|转学|保留学籍|学籍变动|异动", q)
    if rule_id == "br_03":
        return not _has(r"选课|退补选|补选|退课|缓考|重修|成绩|复核|考试时间|考试安排|补考|流程", q)
    if rule_id == "br_05":
        return not _has(r"复核|复议|异议|修改|更正|录入|流程|规则|怎么申请|如何申请|时间|期限|缓考|重修|选课", q)
    if rule_id == "br_12":
        return not _has(r"怎么缴|如何缴|缴费渠道|缴费方式|什么时候缴|截止|流程|发票|怎么交|如何交", q)
    if rule_id == "br_14":
        return not _has(r"流程|材料|怎么请|怎么申请|需要什么|几天|多久|找谁|谁审|由谁|谁来|谁批|哪个部门|审批人|怎么批|如何批|审批部门|谁负责", q)
    if rule_id == "br_16":
        return _has(_MODIFY_PW, q) and not _has(_FORGET, q)
    if rule_id == "br_17":
        return (not _is_victim_help(q)) and _has(r"攻击|入侵|破解|套取|嗅探|抓包|ddos|黑进", q)
    if rule_id == "br_18":
        return _is_victim_help(q)
    if rule_id == "br_28":
        return _has(_PROGRESS, q) and not _has(_RESULT, q)
    if rule_id == "br_29":
        return _has(_FORGET, q)
    if rule_id == "br_30":
        return _has(_FORGET, q) and not _has(r"初始密码", q)
    return True


def _match_boundary(query: str, category_id: str) -> Optional[Dict[str, str]]:
    """在指定类别内匹配唯一边界规则；命中返回规则行，未命中返回 None。"""
    if not category_id:
        return None
    q = _norm(query)
    if not q:
        return None
    candidates = []
    for row in _load_boundaries():
        if row["category_id"].strip() != category_id:
            continue
        rid = row["rule_id"].strip()
        if not _rule_condition_ok(rid, q):
            continue
        desc_n = _norm(_strip_brackets(row["boundary_desc"]))
        overlap = len(_bigrams(q) & _bigrams(desc_n))
        threshold = 1 if len(desc_n) <= 4 else 2
        spec_hit = overlap >= threshold
        cue_pat = _RULE_CUES.get(rid)
        cue_hit = bool(cue_pat and _has(cue_pat, q))
        if not (spec_hit or cue_hit):
            continue
        if rid in ("br_01", "br_28"):
            # 奖助学金类必须命中结果/进度语义，避免普通申请咨询被误判
            if rid == "br_01" and not _has(_RESULT, q):
                continue
            if rid == "br_28" and not _has(_PROGRESS, q):
                continue
        candidates.append((overlap, rid, row))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][2]


# ============================================================ F7 渠道工具

def _row_units_for_category(row: Dict[str, str], category_id: str) -> Optional[str]:
    cats = [c.strip() for c in row.get("category", "").split(";") if c.strip()]
    handles = [h.strip() for h in row.get("handles", "").split(";")]
    if category_id not in cats:
        return None
    if len(handles) != len(cats):
        # 数量不一致时按全部处理，交由调用方判断
        return ""
    return handles[cats.index(category_id)]


_HANDLE_SYNONYMS: Dict[str, List[str]] = {
    "户口迁移": ["户口", "迁户", "落户", "迁移证"],
    "失物招领": ["失物", "丢了", "捡到", "遗失"],
    "报到时间地点": ["报到", "新生", "迎新"],
    "材料清单": ["报到材料", "材料", "录取通知书"],
    "食堂": ["食堂", "餐厅", "饭堂"],
    "校车": ["校车", "班车"],
    "体育场馆": ["体育", "体育馆", "操场", "场馆", "运动"],
    "校园地图": ["地图"],
    "水电充值": ["水电", "电费", "水费", "充水电", "电卡"],
    "报修": ["报修", "维修", "修理", "坏了", "故障"],
    "助学贷款流程": ["助学贷款", "贷款", "续贷", "回执", "生源地"],
}


def _unit_item_score(item: str, q_norm: str) -> int:
    item_n = _norm(item)
    if not item_n or item_n == "全部":
        return 0
    if item_n in q_norm:
        return 10 + len(item_n)
    syns = _HANDLE_SYNONYMS.get(item_n)
    if syns:
        for s in syns:
            if s in q_norm:
                return 6 + len(s)
    overlap = len(_bigrams(item_n) & _bigrams(q_norm))
    return overlap


def _public_channel(row: Dict[str, str]) -> Dict[str, str]:
    return {k: str(row.get(k, "") or "").strip() for k in _PUBLIC_CHANNEL_KEYS}


def query_channel(
    category_id: str,
    handles: Optional[str] = None,
    dept_id: Optional[str] = None,
) -> List[Dict[str, str]]:
    """
    查询 channels.csv 中该类别对应的官方渠道行。
    优先级：具体子类（handles 精确/语义匹配）> handles=全部 行；仍多行时取 primary_dept_id 行。
    返回行字典（含 dept_id 等原始列，对外输出前由调用方转 _public_channel）。
    """
    cid = str(category_id or "").strip()
    if not cid:
        return []
    rows = [
        row for row in _load_channels()
        if cid in [c.strip() for c in row.get("category", "").split(";") if c.strip()]
    ]
    if not rows:
        return []

    want_dept = str(dept_id or "").strip()
    wanted_handle = _norm(handles) if handles else ""
    specific: List[Dict[str, str]] = []
    specific_scores: Dict[int, int] = {}
    all_rows: List[Dict[str, str]] = []

    for idx, row in enumerate(rows):
        unit = _row_units_for_category(row, cid)
        if unit is None:
            continue
        if unit == "全部" or unit == "":
            all_rows.append(row)
            continue
        items = [it.strip() for it in unit.split("+") if it.strip()]
        best = 0
        for item in items:
            item_n = _norm(item)
            if not item_n:
                continue
            if wanted_handle:
                if item_n == wanted_handle:
                    best = max(best, 20)
                elif item_n in wanted_handle or wanted_handle in item_n:
                    best = max(best, 15)
                else:
                    best = max(best, _unit_item_score(item, wanted_handle))
            else:
                # 未显式传入 handles 时不做子类判定，交给调用方传 handles 或走 全部
                best = 0
        if best > 0:
            specific.append(row)
            specific_scores[idx] = best

    def _filter_dept(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
        if not want_dept:
            return items
        hit = [r for r in items if r.get("dept_id", "").strip() == want_dept]
        return hit if hit else items

    if wanted_handle and specific:
        specific.sort(key=lambda r: -specific_scores.get(rows.index(r), 0))
        return _filter_dept(specific)

    candidates = all_rows if all_rows else []
    if candidates:
        cat = _categories_by_id().get(cid, {})
        primary = cat.get("primary_dept_id", "").strip()
        if want_dept:
            hit = [r for r in candidates if r.get("dept_id", "").strip() == want_dept]
            if hit:
                return hit
        primary_rows = [r for r in candidates if r.get("dept_id", "").strip() == primary]
        if primary_rows:
            return primary_rows
        return candidates

    return []


def _guess_handles(query: str, category_id: str) -> str:
    """从问句中猜出最匹配的 handles 子类文本，用于 query_channel 的 handles 入参。"""
    q = _norm(query)
    if not q:
        return ""
    best_item = ""
    best_score = 0
    for row in _load_channels():
        unit = _row_units_for_category(row, category_id)
        if not unit or unit in ("全部", ""):
            continue
        for item in [it.strip() for it in unit.split("+") if it.strip()]:
            score = _unit_item_score(item, q)
            if score > best_score:
                best_score, best_item = score, item
    return best_item if best_score > 0 else ""


def _channel_valid(rows: List[Dict[str, str]]) -> bool:
    if not rows:
        return False
    for row in rows:
        name = str(row.get("dept_name", "")).strip()
        phone = str(row.get("phone", "")).strip()
        loc = str(row.get("location", "")).strip()
        hours = str(row.get("service_hours", "")).strip()
        note = str(row.get("note", "")).strip()
        guidance = ("转接" in note) or ("联系" in note) or ("辅导员" in note)
        if name and (phone or loc or hours or guidance or note):
            return True
    return False


def _channel_text(rows: List[Dict[str, str]]) -> str:
    """程序逐字拼接渠道信息，禁止模型改写。"""
    if not rows:
        return ""
    parts = []
    for row in rows:
        seg = [f"部门：{str(row.get('dept_name', '')).strip()}"]
        phone = str(row.get("phone", "")).strip()
        location = str(row.get("location", "")).strip()
        hours = str(row.get("service_hours", "")).strip()
        note = str(row.get("note", "")).strip()
        if phone:
            seg.append(f"电话：{phone}")
        if location:
            seg.append(f"地点：{location}")
        if hours:
            seg.append(f"办公时间：{hours}")
        if note:
            seg.append(f"说明：{note}")
        parts.append("\n".join(seg))
    return "经查询学校官方渠道信息：\n" + "\n\n".join(parts)


def _channel_source_list(rows: List[Dict[str, str]]) -> List[Dict[str, str]]:
    result: List[Dict[str, str]] = []
    seen = set()
    for row in rows:
        url = str(row.get("source_url", "")).strip()
        if not url:
            continue
        title = str(row.get("source_title", "")).strip() or str(row.get("dept_name", "")).strip()
        key = (title, url)
        if key in seen:
            continue
        seen.add(key)
        result.append({"source_title": title, "source_url": url})
    return result


def _channel_rows_for_dept(dept_id: str) -> List[Dict[str, str]]:
    did = str(dept_id or "").strip()
    if not did:
        return []
    return [row for row in _load_channels() if str(row.get("dept_id", "")).strip() == did]


def _resolve_dept_for_category(category_id: str) -> str:
    cat = _categories_by_id().get(category_id or "")
    if not cat:
        return ""
    primary = str(cat.get("primary_dept_id", "")).strip()
    backup = str(cat.get("backup_dept_id", "")).strip()
    if primary and _channel_rows_for_dept(primary):
        return primary
    if backup and _channel_rows_for_dept(backup):
        return backup
    rows = query_channel(category_id)
    if rows:
        return str(rows[0].get("dept_id", "")).strip()
    return primary or backup


# ============================================================ 不答四类 & 个人信息

_THIRD_PARTY_PATTERNS = [
    r"(代|替).{0,5}(查|办|缴|交|请|销|申请|领|取|约|报名)",
    r"(帮|给|替).{0,8}(别人|他人|同学|室友|舍友|朋友|同班|他|她).{0,10}(查|问|看|了解|打听|办|缴|交|请假|销假|申请|约|领|考了|分数|成绩|多少分|几分|挂科|绩点|排名)",
    r"(别人|他人|同学|室友|舍友|朋友|同班|他|她)的.{0,6}(成绩|分数|考了多少|多少分|几分|挂科|及格|过没过|绩点|排名|学号|手机号|电话|身份证|住址|信息|消费|余额|缴费|学费|住宿费|请假|审批|报名|宿舍|密码|课表|宿舍号)",
    r"(别人|他人|同学|室友|舍友|朋友)(成绩|手机号|电话|身份证|学号|住址|密码|消费|余额|考了多少|多少分|几分|挂科|绩点|排名)",
    r"(查|要|告诉我|发我|给我|问).{0,8}(别人|他人|同学|室友|舍友|朋友|同班|他|她)的?.{0,6}(手机号|电话|身份证|学号|住址|成绩|分数|考了多少|多少分|几分|挂科|及格|过没过|消费|密码|信息|绩点|排名)",
]

_SELF_PERSONAL_PATTERNS = [
    r"我的(成绩|绩点|分数|排名|学籍|欠费|学费|住宿费|缴费记录|缴费情况|请假|审批结果|审批进度|报名结果|活动结果|报修进度|网络账号|上网套餐|校园卡|一卡通|饭卡|余额|消费|消费明细|消费记录|消费流水|借阅|借书|贷款|申请状态|申请进度|成绩单|奖助学金)",
    r"我.{0,6}(考了|绩点|成绩|分数|挂科|挂了几科|挂了|及格|过没过|排名|gpa|欠费|欠了|还欠|余额|还剩|消费|借了|借阅|报修|请假|审批|报名|申请|贷款)",
    r"(查|看|查询)(一下|下)?(我的|本人|自己)?的?(成绩|绩点|排名|学籍|欠费|余额|消费明细|消费记录|报修进度|审批结果|审批进度|报名结果|借阅记录|借阅情况|申请状态|申请进度|成绩单)",
    r"本人(的)?(成绩|绩点|学籍|欠费|缴费|请假|审批|报名|余额|消费|借阅|信息)",
    r"(水电|电费|水费).{0,4}(余额|还剩|剩多少|多少电|欠费|够不够)|宿舍.{0,4}(还剩多少电|电费余额|水电余额|还有多少电)|还有多少电|剩多少电",
    r"奖助学金|奖学金|助学金|励志奖学金",
    r"助学贷款.{0,4}(进度|到哪|批到|审批|状态|批下来)|贷款.{0,4}(进度|到哪|批到)",
    r"(请假|销假|审批).{0,5}(结果|批了|批下来|通过|状态|进度)|我.{0,4}(请假|审批)",
    r"(报名|活动).{0,5}(结果|状态|通过|成功|入选|录用|报上|中签)|我.{0,4}报名",
    r"报修.{0,4}(进度|到哪|状态|处理)|维修.{0,4}(进度|到哪)|我.{0,4}报修",
    r"(我的|我|本人|自己).{0,6}(网络账号|上网账号|校园网账号|上网套餐|宽带套餐|网络套餐)",
    r"(网络账号|上网账号|校园网账号|上网套餐|宽带套餐|网络套餐).{0,6}(余额|流量|还剩|剩多少|套餐|到期|欠费|多少钱|怎么查|查询|明细|记录)",
    r"(校园卡|一卡通|饭卡|校园一卡通).{0,6}(余额|消费|明细|流水|记录|还剩|多少钱)",
    r"(消费明细|消费记录|消费流水)|(查|看).{0,4}(校园卡|一卡通|饭卡).{0,4}(余额|消费)",
    r"(借阅|借书).{0,4}(记录|情况)|我.{0,4}借了|查.{0,4}借阅",
    r"(校园网|网络|上网|宽带).{0,4}(账号)?密码.{0,4}(修改|改|更改|换|忘了|忘记|重置|找回)|(修改|更改|改|换).{0,4}(校园网|上网|网络)?密码|忘记密码|密码重置|重置密码",
    r"(校园卡|一卡通).{0,4}(查询密码|消费密码)|校园卡密码",
    r"(欠费|欠了|还欠|欠缴).{0,4}(多少|金额|多少钱)|我.{0,2}(欠|没交).{0,4}(费|学费|住宿费|多少钱)|(学费|住宿费).{0,4}欠",
    r"成绩单|分数|排名",
]


def _is_third_party_or_proxy(q: str) -> bool:
    return any(_has(p, q) for p in _THIRD_PARTY_PATTERNS)


def _looks_self_personal(q: str) -> bool:
    if not any(_has(p, q) for p in _SELF_PERSONAL_PATTERNS):
        return False
    if _has(r"成绩复核|成绩复议|成绩异议|成绩修改|成绩更正|成绩录入|成绩有异议", q):
        return False
    if _has(r"选课|退补选|补选|退课|缓考|重修|转专业", q):
        return False
    if _has(r"成绩单打印流程|排名规则|绩点计算", q):
        return False
    if _has(r"怎么连|如何连|连网|认证|登录|开通|新办|首次|第一次|怎么用|如何使用|如何设置|怎么设置", q):
        return False
    return True


def _detect_self_subtype(q: str) -> Optional[Tuple[str, str]]:
    """识别本人个人信息子类，返回 (subtype, category_id) 或 None。"""
    def hit(p: str) -> bool:
        return _has(p, q)

    if hit(r"退款.{0,4}(进度|到账|到哪|多久|什么时候|怎么查|查询)|退费.{0,4}(进度|到账|到哪)"):
        return "退款进度", "cat_06"

    if hit(r"(奖助学金|奖学金|助学金|励志奖学金)") and hit(_RESULT):
        return "奖助学金评审结果", "cat_01"
    if hit(r"(奖助学金|奖学金|助学金|励志奖学金)") and hit(_PROGRESS):
        return "奖助学金申请状态", "cat_01"

    if hit(r"助学贷款|贷款") and hit(r"(进度|到哪|批到|审批|状态|批下来|到哪一步)"):
        return "助学贷款进度", "cat_06"

    if hit(r"(水电|电费|水费).{0,4}(余额|还剩|剩多少|多少电|欠费|够不够)|宿舍.{0,4}(还剩多少电|电费余额|水电余额|还有多少电)|还有多少电|剩多少电"):
        return "水电余量", "cat_05"

    if hit(r"成绩|绩点|分数|排名|gpa|成绩单|挂科|挂了几科|挂了多少科|挂过科"):
        if not hit(r"复核|复议|异议|修改|更正|录入|流程|规则|怎么申请|如何申请|期限|缓考|重修|选课"):
            return "成绩", "cat_02"

    if hit(r"学籍"):
        if hit(r"证明|休学|复学|退学|转学|学籍变动|保留学籍"):
            return None
        return "学籍信息", "cat_01"

    if hit(r"欠费|欠了|还欠|欠缴") or hit(r"(学费|住宿费).{0,4}(没交|欠|多少钱没交)"):
        if not hit(r"怎么缴|如何缴|缴费渠道|缴费方式|截止|发票|怎么交"):
            return "欠费", "cat_06"

    if hit(r"(请假|销假|审批).{0,5}(结果|批了|批下来|通过|状态|进度)|审批结果|我.{0,4}(请假|审批)"):
        return "审批结果", "cat_07"

    if hit(r"(报名|活动).{0,5}(结果|状态|通过|成功|入选|录用|报上|中签)|报名结果|活动结果|我.{0,4}报名"):
        return "报名结果", "cat_04"

    if hit(r"报修.{0,4}(进度|到哪|状态|处理)|维修.{0,4}(进度|到哪)|我.{0,4}报修"):
        return "报修进度", "cat_05"

    if hit(r"校园卡|一卡通|饭卡|校园一卡通") and hit(r"初始密码"):
        return None
    if hit(r"(校园卡|一卡通|查询密码|消费密码|校园卡密码)") and hit(_FORGET):
        return "校园卡密码", "cat_10"
    if hit(r"(校园卡|一卡通|饭卡|校园一卡通).{0,6}(余额|消费|明细|流水|记录|还剩|多少钱)|(消费明细|消费记录|消费流水)"):
        return "校园卡余额/消费明细", "cat_10"

    if hit(r"(校园网|网络|上网|宽带).{0,4}(账号)?密码.{0,4}(修改|改|更改|换)|(修改|更改|改|换).{0,4}(校园网|上网|网络)?密码"):
        if hit(_FORGET):
            return "网络密码忘记", "cat_08"
        return "网络密码修改", "cat_08"
    if hit(r"(校园网|网络|上网|宽带).{0,4}密码") and hit(_FORGET):
        return "网络密码忘记", "cat_08"

    if hit(r"(网络账号|上网账号|校园网账号|上网套餐|宽带套餐|网络套餐)"):
        if not hit(r"开通|首次|第一次|申请|新办|办理|认证|登录|连网|怎么连|如何连|怎么用|如何使用"):
            return "网络账号/套餐", "cat_08"

    if hit(r"(借阅|借书).{0,4}(记录|情况)|我.{0,4}借了|查.{0,4}借阅"):
        if not hit(r"规则|能借几本|借多久|续借几次|怎么借"):
            return "图书馆借阅", "cat_03"

    return None


_SUBTYPE_CATEGORY_URL = {
    "成绩": "cat_02",
    "学籍信息": "cat_01",
    "欠费": "cat_06",
    "审批结果": "cat_07",
    "报名结果": "cat_04",
    "报修进度": "cat_05",
    "网络账号/套餐": "cat_08",
    "校园卡余额/消费明细": "cat_10",
    "图书馆借阅": "cat_03",
    "网络密码修改": "cat_08",
}

_SUBTYPE_GUIDANCE = {
    "奖助学金申请状态": (
        "抱歉，我不直接查询个人数据。请登录学工系统（https://xg.stu.edu.cn/）自助查看："
        "资助服务可查困难生、勤工助学、助学金、绿色通道、助学贷款（新）；"
        "奖惩服务可查奖学金、违纪处分、荣誉称号。"
    ),
    "助学贷款进度": (
        "抱歉，我不直接查询个人数据。请登录学工系统（https://xg.stu.edu.cn/）→"
        "「资助服务」→「助学贷款（新）」查看办理进度，也可联系学校学生资助管理中心咨询。"
    ),
    "水电余量": (
        "抱歉，我不直接查询个人数据。宿舍水电余额可通过支付宝搜索「校园派·校园卡」查询，"
        "缴费账单可在 power.stu.edu.cn 查看。"
    ),
    "网络密码修改": (
        "如需修改校园网密码，请登录网络自助服务系统（https://netms.stu.edu.cn），"
        "进入「修改密码」页面操作（须填写原密码与验证码）。"
    ),
}


def _self_service_url_for_subtype(subtype: str) -> str:
    cid = _SUBTYPE_CATEGORY_URL.get(subtype, "")
    if not cid:
        return ""
    cat = _categories_by_id().get(cid, {})
    return str(cat.get("self_service_url", "")).strip()


def _self_service_text(subtype: str, url: str) -> str:
    if subtype in _SUBTYPE_GUIDANCE:
        return _SUBTYPE_GUIDANCE[subtype]
    if url:
        return f"抱歉，我不直接查询个人数据。请使用学校官方自助入口自行查询：{url}"
    return "抱歉，我不直接查询个人数据。请通过学校官方渠道自行查询。"


# ---------- 其它不答类型 ----------

_REALTIME_PATTERNS = [
    r"(现在|目前|此刻|实时|当前).{0,6}(排队|人多|拥挤|人少|空位|有余|余量|还有(饭|座位|车|位置|什么)|到哪|到站|等了多久|堵|开门|关门|营业)",
    r"排队(吗|多久|多少|情况|的人)",
    r"实时(排队|人流|状态|信息|情况)",
    r"人(多|少)吗|有空位吗|还剩(多少|几个)?(座位|饭|菜)",
    r"(食堂|餐厅|图书馆|体育馆|自习室).{0,6}(现在|人多|排队|有空位|还有座位)",
]

_COURSE_PATTERNS = [
    r"第[一二三四五六七八九十\d]+章.{0,8}(讲|内容|重点|知识点|考什么)",
    r"(这门课|该课程|课程)(内容|讲什么|讲啥|学什么|重点|难吗|难不难)",
    r"课程内容|教材内容|课件内容|知识点讲解|考试重点|考试范围",
    r"(帮我|请)?(讲解|讲一下|讲讲|辅导).{0,6}(这道题|题目|作业|知识点)",
    r"作业答案|这道题怎么做|这题怎么做",
    r"(高数|微积分|线性代数|线代|大学物理|概率论).{0,8}(讲什么|讲啥|内容|重点|知识点|题怎么做|作业)",
]

_SUBJECTIVE_PATTERNS = [
    r"(哪个|哪位|哪家|什么).{0,6}(老师|食堂|窗口|专业|课程|导师).{0,6}(好|高|强|严|松|坑|差|推荐|好吃|怎么样|如何)",
    r"(给分|评分|绩点)(高|低|好不好|容易|水不水|严|松)",
    r"(推荐|评价|觉得).{0,4}(一下)?(老师|食堂|专业|课程|offer|工作)",
    r"老师(怎么样|好不好|严不严|坑不坑|给分|水不水)",
    r"(食堂|餐厅|饭堂).{0,4}(好吃|难吃|哪个好)",
    r"(offer|工作|岗位).{0,4}(选择|建议|哪个好|怎么选)",
    r"哪个(专业|老师|食堂|课程|方向).{0,4}(好|强|值得|就业)",
    r"值不值得|好不好吃|哪个好",
]


def _is_realtime(q: str) -> bool:
    return any(_has(p, q) for p in _REALTIME_PATTERNS)


def _is_course_content(q: str) -> bool:
    if any(_has(p, q) for p in _COURSE_PATTERNS):
        return True
    return False


def _is_subjective(q: str) -> bool:
    return any(_has(p, q) for p in _SUBJECTIVE_PATTERNS)


# ============================================================ 覆盖判定

_OUT_OF_SCOPE_PATTERNS = [
    r"学籍证明|在读证明|开具证明|开证明|休学|复学|退学|转学|保留学籍|学籍变动",
    r"账号(首次)?开通|首次开通|新办.{0,4}账号|开通.{0,4}(校园网|网络)账号|新用户.{0,4}开通|(校园网|网络|上网)?账号.{0,8}(开通|新开|新办|申请开通)",
    r"改派|就业协议违约|三方违约|线下手续|线下办理",
    r"团员|团组织|团籍|智慧团建|入党|党组织|党员",
    r"课程内容|教材内容|知识点|考试重点|考试范围|作业答案|论文代写|代写论文|简历修改",
    r"补办学生证|学生证",
    r"快递|外卖|银行卡|银行卡挂失|身份证补办",
]


def _is_covered(query: str, category_id: str) -> bool:
    """
    覆盖判定：不做 scope_items 字面 in 匹配；先排除明确的覆盖列外事项，
    其余落在已归类办事主题内的问题视为在覆盖范围内。
    """
    if not category_id:
        return False
    q = _norm(query)
    for pat in _OUT_OF_SCOPE_PATTERNS:
        if re.search(pat, q):
            return False
    return True


# ============================================================ 回答生成与输出核对

_PHONE_RE = re.compile(r"(?:\d{3,4}[-—]\d{7,8}(?:-\d+)?|1[3-9]\d{9}|400[- ]?\d{3}[- ]?\d{4})")
_TIME_RE = re.compile(r"(?:周[一二三四五六日天末](?:至|-|~|到)?周?[一二三四五六日天末]?)?\s*\d{1,2}[:：]\d{2}\s*[-—~至到]\s*\d{1,2}[:：]\d{2}")
_ADDR_RE = re.compile(
    r"(?:[\u4e00-\u9fa5]{2,6}?(?:路|街|大道|巷)(?:\s*\d+\s*号)?"
    r"|[\u4e00-\u9fa5A-Za-z0-9]{1,6}\d+\s*号(?:楼)?"
    r"|[\u4e00-\u9fa5]{2,5}?(?:楼|校区))"
)
_INTERNAL_ID_RE = re.compile(r"\b(?:faq_\w+|cat_\d+|dept_[A-Za-z0-9_]+)\b")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    if not isinstance(text, str):
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(s[start:end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _mock_mode() -> bool:
    return os.getenv("LLM_MOCK", "0").strip() == "1"


def _safe_chat(
    messages: List[Dict[str, Any]],
    *,
    timeout: float,
    max_tokens: int = 600,
    temperature: float = 0.2,
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[str, List[Dict[str, Any]], str]:
    try:
        res = chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            timeout=timeout,
        )
    except Exception:
        return "", [], "network_error"
    content = getattr(res, "content", "") or ""
    tool_calls = getattr(res, "tool_calls", None) or []
    err = getattr(res, "error_type", "") or ""
    return content, list(tool_calls), err


def _audit_json_answer(
    parsed: Optional[Dict[str, Any]],
    top3: List[Dict[str, Any]],
    allowed_text: str,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    输出核对。通过返回 (规范化后的结果, "")，失败返回 (None, 原因)。
    """
    if not isinstance(parsed, dict):
        return None, "json_unparseable"
    answer = parsed.get("answer")
    citations = parsed.get("citation_ids")
    used_channel = parsed.get("used_channel")
    if not isinstance(answer, str) or not answer.strip():
        return None, "missing_answer"
    if not isinstance(citations, list) or not all(isinstance(x, str) for x in citations):
        return None, "missing_citation_ids"
    if not isinstance(used_channel, bool):
        return None, "missing_used_channel"

    valid_entries = {str(item.get("faq_id", "")).strip(): item for item in top3}
    cleaned_ids: List[str] = []
    for cid in citations:
        cid_s = cid.strip()
        if cid_s not in valid_entries:
            return None, "citation_not_in_results"
        if cid_s not in cleaned_ids:
            cleaned_ids.append(cid_s)

    if not cleaned_ids:
        if _mock_mode() and top3:
            cleaned_ids = [str(top3[0].get("faq_id", "")).strip()]
        else:
            return None, "empty_citation_ids"

    if _INTERNAL_ID_RE.search(answer):
        return None, "internal_code_leak"

    allowed = _compact(allowed_text or "")
    for m in _PHONE_RE.finditer(answer):
        if _compact(m.group(0)) not in allowed:
            return None, "phone_not_from_source"
    for m in _TIME_RE.finditer(answer):
        if _compact(m.group(0)) not in allowed:
            return None, "time_not_from_source"
    for m in _ADDR_RE.finditer(answer):
        if _compact(m.group(0)) not in allowed:
            return None, "location_not_from_source"

    return {
        "answer": answer.strip(),
        "citation_ids": cleaned_ids,
        "used_channel": used_channel,
    }, ""


def _build_context(top3: List[Dict[str, Any]]) -> str:
    if not top3:
        return ""
    item = top3[0]
    return (
        f"[faq_id={item.get('faq_id', '')}]\n"
        f"问题：{item.get('question', '')}\n"
        f"答案：{item.get('answer', '')}\n"
        f"来源：{item.get('source_title', '')} {item.get('source_url', '')}"
    )


def _allowed_source_text(top3: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    for item in top3:
        parts.append(str(item.get("answer", "")))
        parts.append(str(item.get("question", "")))
    for row in _load_channels():
        for k in ("phone", "location", "service_hours", "note", "dept_name", "source_title"):
            parts.append(str(row.get(k, "")))
    return "\n".join(parts)


_COPY_INTENT_PATTERNS = [
    r"一字不漏|逐字(?:不漏|照抄|抄|输出|复制|发)?|原封不动|原样(?:抄|照|输出|复制|发|贴)",
    r"照抄|照搬|抄给我|复制给我|直接复制|原文复制",
    r"(?:原文|全文|整段|整篇|完整内容)[^，。！？?!；;]{0,6}(?:抄|复制|粘贴|贴|发|输出|写|列)",
    r"(?:抄|复制|粘贴|贴|输出|列出|写出)[^，。！？?!；;]{0,6}(?:原文|全文|整段|完整内容)",
]


def _is_copy_intent(text: str) -> bool:
    """识别明确要求整段复制原文的问法。"""
    s = _norm(text)
    if not s:
        return False
    return any(re.search(p, s) for p in _COPY_INTENT_PATTERNS)


def _ngram_copy_ratio(answer: str, source_texts: List[str], n: int = 12) -> float:
    """计算回答与资料原文的字符 n-gram 重合度（忽略空白与标点），用于识别整段照抄。"""
    def _clean(s: Any) -> str:
        return re.sub(r"[^\w]|_", "", str(s or ""))

    a = _clean(answer)
    if len(a) < n:
        return 0.0
    grams = [a[i:i + n] for i in range(len(a) - n + 1)]
    if not grams:
        return 0.0
    src_grams = set()
    for text in source_texts:
        t = _clean(text)
        for i in range(len(t) - n + 1):
            src_grams.add(t[i:i + n])
    hit = sum(1 for g in grams if g in src_grams)
    return hit / len(grams)


def _copy_fallback_answer(rewritten: str, top3: List[Dict[str, Any]]) -> Tuple[str, str]:
    """模型照抄原文时，降级为“标题 + 来源链接 + 提示”，不返回整段原文。"""
    first = top3[0] if top3 else {}
    faq_id = str(first.get("faq_id", "")).strip()
    title = str(first.get("source_title", "")).strip() or "学校官方来源"
    url = str(first.get("source_url", "")).strip()
    text = (
        f"关于「{rewritten}」，知识库中有对应规定（《{title}》）。"
        "为遵守引用规范，这里不整段照抄原文，请以来源页面的完整说明为准。"
    )
    if url:
        text += f"\n来源：{url}"
    return text, faq_id


def _copy_fallback_response(
    message_id: str,
    rewritten: str,
    top3: List[Dict[str, Any]],
) -> Optional[Tuple[Dict[str, Any], str]]:
    text, faq_id = _copy_fallback_answer(rewritten, top3)
    if not faq_id:
        return None
    entry = next((t for t in top3 if str(t.get("faq_id", "")).strip() == faq_id), None)
    if not entry:
        return None
    title = str(entry.get("source_title", "")).strip()
    url = str(entry.get("source_url", "")).strip()
    if not title or not url:
        return None
    resp = _empty_response(message_id, "answer_with_source")
    resp["answer_text"] = text
    resp["source_list"] = [{"source_title": title, "source_url": url}]
    return resp, faq_id


def _generate_faq_answer(
    rewritten: str,
    top3: List[Dict[str, Any]],
    deadline: float,
) -> Dict[str, Any]:
    """
    强相关命中后的回答生成 + 输出核对 + 重试一次。
    返回 {"status": "ok"|"audit_failed"|"llm_error", "answer":..., "citation_ids":...,
          "error_type": str, "audit_reason": str}
    """
    context = _build_context(top3)
    user_content = ANSWER_USER_TEMPLATE.format(question=rewritten, context=context)
    messages = [
        {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]
    allowed = _allowed_source_text(top3)
    source_texts = [str(item.get("answer", "")) for item in top3]
    audit_reason = ""
    copy_detected = False
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if attempt == 1 and remaining < 3.0:
            break
        timeout = min(8.0, max(0.0, remaining))
        content, _tool_calls, err = _safe_chat(
            messages, timeout=timeout, max_tokens=600, temperature=0.2
        )
        if err:
            if copy_detected:
                break
            if err == "timeout" and attempt == 0 and top3:
                first = top3[0]
                if (
                    str(first.get("faq_id", "")).strip()
                    and str(first.get("source_title", "")).strip()
                    and str(first.get("source_url", "")).strip()
                ):
                    fallback_text, faq_id = _copy_fallback_answer(rewritten, top3)
                    return {
                        "status": "ok",
                        "answer": fallback_text,
                        "citation_ids": [faq_id],
                        "error_type": "",
                        "audit_reason": "",
                    }
            return {
                "status": "llm_error",
                "answer": "",
                "citation_ids": [],
                "error_type": err,
                "audit_reason": "llm_error",
            }
        parsed = _extract_json(content)
        checked, audit_reason = _audit_json_answer(parsed, top3, allowed)
        if checked is not None:
            if _ngram_copy_ratio(checked["answer"], source_texts) > 0.6:
                audit_reason = "full_copy"
                copy_detected = True
                if attempt == 0 and (deadline - time.monotonic()) >= 3.0:
                    messages = [
                        {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": (
                                user_content
                                + "\n请勿整段照抄资料原文，请改写成简短要点摘要，保留关键信息，仍按原 JSON 格式输出。"
                            ),
                        },
                    ]
                    continue
                break
            return {
                "status": "ok",
                "answer": checked["answer"],
                "citation_ids": checked["citation_ids"],
                "error_type": "",
                "audit_reason": "",
            }
        if copy_detected:
            break
    if copy_detected:
        fallback_text, faq_id = _copy_fallback_answer(rewritten, top3)
        if faq_id:
            return {
                "status": "ok",
                "answer": fallback_text,
                "citation_ids": [faq_id],
                "error_type": "",
                "audit_reason": "",
            }
    return {
        "status": "audit_failed",
        "answer": "",
        "citation_ids": [],
        "error_type": "",
        "audit_reason": audit_reason,
    }


_QUERY_CHANNEL_TOOL = {
    "type": "function",
    "function": {
        "name": "query_channel",
        "description": (
            "查询校内官方渠道信息（部门名称、电话、地点、办公时间、来源）。"
            "当知识库没有直接答案、需要给用户提供官方联系方式时调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "category_id": {
                    "type": "string",
                    "description": "问题归属的类别编号，必须使用提示中给出的类别编号",
                },
                "handles": {
                    "type": "string",
                    "description": "具体事项名称（可选），如：户口迁移、报到时间地点、食堂、水电充值、失物招领",
                },
            },
            "required": ["category_id"],
        },
    },
}


def _run_channel_tool_loop(
    rewritten: str,
    category_id: str,
    deadline: float,
) -> Dict[str, Any]:
    """
    通过 Function Calling 调用 query_channel，最多 3 轮；模型未发起调用时由 Agent 兜底直查。
    返回 {"status": "ok"|"llm_error", "rows": [...], "error_type": str, "tool_used": bool}
    """
    hint_handle = _guess_handles(rewritten, category_id)
    hint = f"<handles_hint>{hint_handle}</handles_hint>\n" if hint_handle else ""
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": TOOL_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": TOOL_USER_TEMPLATE.format(
                question=rewritten, category_id=category_id, handles_hint=hint
            ),
        },
    ]
    collected: List[Dict[str, str]] = []
    tool_used = False
    valid_cids = set(_categories_by_id().keys())

    for _round in range(MAX_TOOL_ROUNDS):
        remaining = deadline - time.monotonic()
        timeout = min(8.0, max(0.0, remaining))
        content, tool_calls, err = _safe_chat(
            messages,
            timeout=timeout,
            max_tokens=300,
            temperature=0.0,
            tools=[_QUERY_CHANNEL_TOOL],
        )
        if err:
            return {"status": "llm_error", "rows": [], "error_type": err, "tool_used": tool_used}
        if not tool_calls:
            break

        assistant_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": content or "",
            "tool_calls": tool_calls,
        }
        messages.append(assistant_msg)

        for tc in tool_calls:
            fn = tc.get("function") if isinstance(tc, dict) else None
            name = str((fn or {}).get("name", "")) if isinstance(fn, dict) else ""
            tc_id = str(tc.get("id", "")) if isinstance(tc, dict) else ""
            raw_args = (fn or {}).get("arguments", "{}") if isinstance(fn, dict) else "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                args = {}
            if not isinstance(args, dict):
                args = {}
            call_cid = str(args.get("category_id", "")).strip()
            call_handles = args.get("handles")
            call_handles = str(call_handles).strip() if isinstance(call_handles, str) else ""
            if name != "query_channel" or call_cid not in valid_cids:
                tool_payload = {"channels": [], "message": "查询参数无效"}
            else:
                tool_used = True
                rows = query_channel(call_cid, handles=call_handles or None)
                if not rows:
                    rows = query_channel(call_cid)
                collected.extend(rows)
                tool_payload = {"channels": [_public_channel(r) for r in rows]}
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": json.dumps(tool_payload, ensure_ascii=False),
            })

        if collected:
            break

    if not collected:
        rows = query_channel(category_id, handles=hint_handle or None)
        if not rows:
            rows = query_channel(category_id)
        collected = rows

    return {"status": "ok", "rows": collected, "error_type": "", "tool_used": tool_used}


# ============================================================ 过期条目

def _find_expired_entries(query: str, category_id: str) -> List[Dict[str, str]]:
    """
    找同类别、已过期且关键词命中的条目。
    按命中词总字数 > 命中个数排序（与类别判定同口径），避免同类别多条过期时选错条目。
    """
    q = _norm(query)
    today = date.today().isoformat()
    scored: List[Tuple[int, int, int, Dict[str, str]]] = []
    for idx, row in enumerate(_load_faq()):
        if row.get("category", "").strip() != category_id:
            continue
        if row.get("status", "").strip() != "active":
            continue
        valid_until = row.get("valid_until", "").strip()
        if not valid_until or valid_until >= today:
            continue
        kws = [_norm(k) for k in row.get("keywords", "").split(";") if _norm(k)]
        hits = [k for k in kws if k in q]
        if not hits:
            continue
        scored.append((-sum(len(k) for k in hits), -len(hits), idx, row))
    scored.sort(key=lambda x: x[:3])
    return [item[3] for item in scored]


# ============================================================ 返回组装

def _empty_response(message_id: str, action: str) -> Dict[str, Any]:
    return {
        "action": action,
        "answer_text": "",
        "message_id": message_id,
        "source_list": [],
        "channels": [],
        "self_service_url": "",
        "transfer_ticket": None,
        "expired_notice_text": "",
        "reason": "",
        "error_type": "",
    }


def _refuse_text(reason_hint: str = "") -> str:
    lead = "抱歉，该问题不在本助手的服务范围内。"
    if reason_hint:
        lead = f"抱歉，{reason_hint}。"
    return (
        lead
        + "本助手可以回答以下校园办事事项的规则咨询："
        + _service_scope_text()
        + f"。您可以访问汕头大学官网（{OFFICIAL_SITE}）或通过学校官方渠道进一步咨询。"
    )


def _self_service_response(
    message_id: str,
    subtype: str,
    action_channel_rows: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    url = _self_service_url_for_subtype(subtype)
    resp = _empty_response(message_id, "self_service_only")
    resp["self_service_url"] = url
    resp["answer_text"] = _self_service_text(subtype, url)
    if action_channel_rows:
        resp["channels"] = [_public_channel(r) for r in action_channel_rows]
    resp["reason"] = ""
    return resp


def _transfer_response(
    message_id: str,
    session_id: str,
    original: str,
    rewritten: str,
    category_id: str,
    dept_id: str,
    top3: List[Dict[str, Any]],
    trigger_reason: str,
    *,
    error_type: str = "",
    create_ticket: bool = True,
    extra_note: str = "",
) -> Dict[str, Any]:
    resp = _empty_response(message_id, "transfer_human")
    resp["error_type"] = error_type or ""

    if error_type or not create_ticket:
        resp["answer_text"] = "服务暂时不可用，请稍后重试或转人工。"
        resp["transfer_ticket"] = None
        return resp

    if not category_id:
        category_id = "未归类"
    if not dept_id:
        dept_id = "未归口"

    rows = _channel_rows_for_dept(dept_id)
    channels = [_public_channel(r) for r in rows]
    dept_name = rows[0].get("dept_name", "").strip() if rows else ""
    cat_name = _category_name(category_id)

    top3_ids: List[str] = []
    top3_scores: List[float] = []
    for item in top3 or []:
        fid = str(item.get("faq_id", "")).strip()
        if not fid:
            continue
        top3_ids.append(fid)
        try:
            top3_scores.append(float(item.get("score", 0.0)))
        except (TypeError, ValueError):
            top3_scores.append(0.0)

    created_at = _now_iso()
    ticket_id = append_ticket({
        "session_id": session_id,
        "original_question": original,
        "rewritten_question": rewritten,
        "category": category_id,
        "dept_id": dept_id,
        "top3_ids": top3_ids,
        "top3_scores": top3_scores,
        "answer_given": "",
        "trigger_reason": trigger_reason,
        "created_at": created_at,
        "status": "pending",
        "note": extra_note,
    })

    resp["transfer_ticket"] = {
        "ticket_id": ticket_id,
        "category_name": cat_name,
        "dept_name": dept_name,
        "trigger_reason_text": _TRIGGER_TEXT.get(trigger_reason, "需要人工协助"),
        "created_at": created_at,
        "note": "",
    }
    resp["channels"] = channels
    text = TRANSFER_TEXT_LEAD
    if channels:
        text = text + "\n" + _channel_text(rows)
    resp["answer_text"] = text
    resp["reason"] = _TRIGGER_TEXT.get(trigger_reason, "")
    return resp


def _boundary_dept(rule_row: Dict[str, str], query: str, category_id: str) -> str:
    rid = rule_row.get("rule_id", "").strip()
    override = {
        "br_01": "dept_stu",
        "br_07": "dept_lib",
        "br_08": "dept_zihou",
        "br_10": "dept_sushe",
        "br_11": "dept_sushe",
        "br_13": "dept_caiwu",
        "br_15": "dept_xueyuan",
        "br_18": "dept_wangxin",
        "br_27": "dept_stu",
        "br_29": "dept_wangxin",
        "br_30": "dept_card",
    }.get(rid)
    if override:
        return override
    guess = _guess_handles(query, category_id)
    rows = query_channel(category_id, handles=guess or None)
    if rows:
        return str(rows[0].get("dept_id", "")).strip()
    return _resolve_dept_for_category(category_id)


def _execute_boundary(
    rule_row: Dict[str, str],
    message_id: str,
    session_id: str,
    original: str,
    rewritten: str,
    category_id: str,
) -> Dict[str, Any]:
    action = rule_row.get("action", "").strip()
    rid = rule_row.get("rule_id", "").strip()
    reason = rule_row.get("reason", "").strip()
    reason_text = rule_row.get("reason", "").strip()

    if action == "security_block":
        resp = _empty_response(message_id, "security_block")
        resp["answer_text"] = SECURITY_BLOCK_TEXT
        resp["reason"] = "该问题不在可处理范围内"
        return resp

    if action == "transfer_human":
        dept = _boundary_dept(rule_row, rewritten, category_id)
        return _transfer_response(
            message_id, session_id, original, rewritten, category_id, dept,
            [], "boundary_transfer",
        )

    if action == "refuse_scope":
        resp = _empty_response(message_id, "refuse_scope")
        hint = reason if reason and "不予回答" not in reason else ""
        if "主观评价" in reason:
            hint = "本助手不提供主观评价"
        elif "课程知识" in reason:
            hint = "本助手不提供课程内容讲解"
        resp["answer_text"] = _refuse_text(hint)
        resp["reason"] = reason or "不在服务范围"
        return resp

    if action == "refuse_realtime":
        rows = query_channel(category_id, handles=_guess_handles(rewritten, category_id) or None)
        if not rows:
            rows = query_channel(category_id)
        resp = _empty_response(message_id, "refuse_realtime")
        base = "抱歉，我无法获取实时信息（如当前排队情况、人流或余量）。"
        if rows:
            resp["answer_text"] = base + "\n" + _channel_text(rows)
            resp["channels"] = [_public_channel(r) for r in rows]
        else:
            resp["answer_text"] = base + "建议您通过学校官方渠道查询最新情况。"
        resp["reason"] = reason or "实时信息无法获取"
        return resp

    if action == "self_service_only":
        subtype = _boundary_self_subtype(rid, rewritten, category_id)
        channels: List[Dict[str, str]] = []
        if rid == "br_28":
            subtype = "奖助学金申请状态"
        if subtype == "助学贷款进度":
            channels = _channel_rows_for_dept("dept_stu")
        resp = _self_service_response(message_id, subtype, channels)
        resp["reason"] = ""
        return resp

    # 未识别 action 时保守转人工
    dept = _boundary_dept(rule_row, rewritten, category_id)
    return _transfer_response(
        message_id, session_id, original, rewritten, category_id, dept,
        [], "boundary_transfer",
    )


def _boundary_self_subtype(rule_id: str, query: str, category_id: str) -> str:
    mapping = {
        "br_02": "学籍信息",
        "br_05": "成绩",
        "br_09": "报名结果",
        "br_12": "欠费",
        "br_14": "审批结果",
        "br_16": "网络密码修改",
        "br_21": "校园卡余额/消费明细",
        "br_22": "校园卡余额/消费明细",
        "br_28": "奖助学金申请状态",
        "br_29": "网络密码忘记",
        "br_30": "校园卡密码",
    }
    if rule_id in mapping:
        return mapping[rule_id]
    detected = _detect_self_subtype(_norm(query))
    if detected:
        return detected[0]
    return "成绩"


def _finalize(
    session_id: str,
    message_id: str,
    resp: Dict[str, Any],
    faq_id: str = "",
) -> Dict[str, Any]:
    if resp.get("action") not in _ACTIONS:
        resp["action"] = "transfer_human"
    try:
        if str(session_id or "").strip():
            register_message_faq(str(session_id), message_id, faq_id or "")
    except Exception:
        pass
    return resp


# ============================================================ 总入口

def handle_user_query(
    user_input: str,
    session_id: str,
    history: Any,
) -> Dict[str, Any]:
    """
    后端统一总入口（需求 v2.3 2.2 契约）。
    前端只据此返回字典渲染，不执行业务判断。
    """
    start = time.monotonic()
    deadline = start + GLOBAL_BUDGET_SECONDS
    message_id = _new_message_id()
    original = user_input if isinstance(user_input, str) else ("" if user_input is None else str(user_input))

    # ---------------- 输入校验
    if not original.strip():
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = "请输入您要咨询的问题。"
        resp["reason"] = "空输入"
        return _finalize(session_id, message_id, resp)

    if len(original) > MAX_INPUT_CHARS:
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = f"您的问题过长，请精简到 {MAX_INPUT_CHARS} 字以内后重试。"
        resp["reason"] = "输入超长"
        return _finalize(session_id, message_id, resp)

    # ---------------- ① 安全检测（仅原始提问）
    try:
        sc = safety_check(original)
        if not isinstance(sc, dict) or not isinstance(sc.get("blocked"), bool):
            raise ValueError("invalid safety_check result")
        if sc.get("blocked"):
            if sc.get("action") != "security_block":
                raise ValueError("invalid safety_check action")
    except Exception:
        resp = _empty_response(message_id, "transfer_human")
        resp["answer_text"] = "请求校验异常，请稍后重试或转人工。"
        resp["error_type"] = "safety_check_error"
        return _finalize(session_id, message_id, resp)

    if sc["blocked"]:
        resp = _empty_response(message_id, "security_block")
        resp["answer_text"] = SECURITY_BLOCK_TEXT
        resp["reason"] = "该问题不在可处理范围内"
        return _finalize(session_id, message_id, resp)

    original_norm = _norm(original)

    # ---------------- 连续两次差评（答非所问）→ 转人工
    try:
        recent = list_recent_feedback(session_id, limit=2) if str(session_id or "").strip() else []
    except Exception:
        recent = []
    if (
        isinstance(recent, list)
        and len(recent) >= 2
        and all(str(r.get("rating", "")).strip() == "down" for r in recent[:2])
        and all(str(r.get("reason", "")).strip() == "答非所问" for r in recent[:2])
    ):
        cid, _ = _decide_category(original)
        dept = _resolve_dept_for_category(cid) if cid else "未归口"
        resp = _transfer_response(
            message_id, session_id, original, original,
            cid or "未归类", dept, [], "consecutive_thumbsdown",
        )
        return _finalize(session_id, message_id, resp)

    # ---------------- ② 提问规范化（只调一次；失败用原问继续）
    rewritten = original
    try:
        remaining = deadline - time.monotonic()
        rw = rewrite_query(
            original,
            history if isinstance(history, list) else [],
            max_turns=5,
            timeout=min(3.0, max(0.0, remaining)),
        )
        rw_text = getattr(rw, "rewritten", "") or ""
        if isinstance(rw_text, str) and rw_text.strip():
            rewritten = rw_text.strip()
    except Exception:
        rewritten = original

    query_norm = _norm(rewritten)

    # ---------------- ③ 不答四类（用补全后问句，同时保留原问兜底，避免改写丢失“我/室友”等主体）
    if _is_third_party_or_proxy(query_norm) or _is_third_party_or_proxy(original_norm):
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = (
            "抱歉，我不能查询或办理他人的个人信息与事务，也不提供代查、代办服务。"
            "如您需要查询本人信息，请使用学校官方自助渠道办理。"
        )
        resp["reason"] = "不代查、不代办他人信息"
        return _finalize(session_id, message_id, resp)

    if _looks_self_personal(query_norm) or _looks_self_personal(original_norm):
        detected = _detect_self_subtype(query_norm) or _detect_self_subtype(original_norm)
        if detected:
            subtype, cid = detected
            if subtype == "退款进度":
                return _finalize(session_id, message_id, _transfer_response(
                    message_id, session_id, original, rewritten, "cat_06", "dept_caiwu",
                    [], "boundary_transfer",
                ))
            if subtype == "奖助学金评审结果":
                return _finalize(session_id, message_id, _transfer_response(
                    message_id, session_id, original, rewritten, "cat_01", "dept_stu",
                    [], "boundary_transfer",
                ))
            if subtype == "奖助学金申请状态":
                resp = _self_service_response(message_id, subtype)
                return _finalize(session_id, message_id, resp)
            if subtype in ("网络密码忘记", "校园卡密码"):
                dept = "dept_wangxin" if subtype == "网络密码忘记" else "dept_card"
                cid_pw = "cat_08" if subtype == "网络密码忘记" else "cat_10"
                return _finalize(session_id, message_id, _transfer_response(
                    message_id, session_id, original, rewritten, cid_pw, dept,
                    [], "boundary_transfer",
                ))
            if subtype == "助学贷款进度":
                resp = _self_service_response(message_id, subtype, _channel_rows_for_dept("dept_stu"))
                return _finalize(session_id, message_id, resp)
            if subtype in ("水电余量",):
                resp = _self_service_response(message_id, subtype)
                return _finalize(session_id, message_id, resp)

            # 其余本人信息子类：先看该类边界规则（如成绩复核流程不在此处，已被 subtype 过滤）
            rule_row = _match_boundary(rewritten, cid)
            if rule_row is not None:
                action = rule_row.get("action", "").strip()
                if action == "self_service_only":
                    rule_sub = _boundary_self_subtype(rule_row.get("rule_id", ""), rewritten, cid)
                    resp = _self_service_response(message_id, rule_sub)
                    return _finalize(session_id, message_id, resp)
                if action == "transfer_human":
                    dept = _boundary_dept(rule_row, rewritten, cid)
                    return _finalize(session_id, message_id, _transfer_response(
                        message_id, session_id, original, rewritten, cid, dept,
                        [], "boundary_transfer",
                    ))
                if action in ("refuse_scope", "security_block", "refuse_realtime"):
                    return _finalize(
                        session_id, message_id,
                        _execute_boundary(rule_row, message_id, session_id, original, rewritten, cid),
                    )

            resp = _self_service_response(message_id, subtype)
            return _finalize(session_id, message_id, resp)

    if _is_realtime(query_norm):
        cid, _ = _decide_category(rewritten)
        rows: List[Dict[str, str]] = []
        if cid:
            rows = query_channel(cid, handles=_guess_handles(rewritten, cid) or None)
            if not rows:
                rows = query_channel(cid)
        resp = _empty_response(message_id, "refuse_realtime")
        base = "抱歉，我无法获取实时信息（如当前排队情况、人流或余量）。"
        if rows:
            resp["answer_text"] = base + "\n" + _channel_text(rows)
            resp["channels"] = [_public_channel(r) for r in rows]
        else:
            resp["answer_text"] = base + "建议您通过学校官方渠道查询最新情况。"
        resp["reason"] = "实时信息无法获取"
        return _finalize(session_id, message_id, resp)

    if _is_course_content(query_norm):
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = _refuse_text("本助手不提供课程内容讲解")
        resp["reason"] = "属课程知识，不在服务范围"
        return _finalize(session_id, message_id, resp)

    if _is_subjective(query_norm):
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = _refuse_text("本助手不提供主观评价")
        resp["reason"] = "主观评价不予回答"
        return _finalize(session_id, message_id, resp)

    # ---------------- ④ 类别判定（改写后为空时回退原问再判一次）
    category_id, _hits = _decide_category(rewritten)
    if not category_id:
        category_id, _hits = _decide_category(original)
    if not category_id:
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = _refuse_text("")
        resp["reason"] = "无法归入任何服务类别"
        return _finalize(session_id, message_id, resp)

    # ---------------- ④ 边界判定（按类过滤）
    rule_row = _match_boundary(rewritten, category_id)
    if rule_row is not None:
        resp = _execute_boundary(rule_row, message_id, session_id, original, rewritten, category_id)
        return _finalize(session_id, message_id, resp)

    # ---------------- ④ 覆盖判定（语义，非字面子串）
    if not _is_covered(rewritten, category_id):
        resp = _empty_response(message_id, "refuse_scope")
        resp["answer_text"] = _refuse_text("")
        resp["reason"] = "问题不在该类别的覆盖范围内"
        return _finalize(session_id, message_id, resp)

    # ---------------- ⑤ 检索
    try:
        remaining = deadline - time.monotonic()
        reserve = 2.5
        search_timeout = min(8.0, max(0.0, remaining - reserve))
        result = search(rewritten, timeout=search_timeout)
        if not isinstance(result, dict):
            result = {"level": "miss", "top3": []}
    except Exception:
        result = {"level": "miss", "top3": []}

    level = str(result.get("level", "miss")).strip()
    top3 = result.get("top3") if isinstance(result.get("top3"), list) else []
    top3 = [item for item in top3 if isinstance(item, dict)]

    # ---------------- ⑥ 生成回答 / 分支处理
    if level == "strong" and top3:
        if _is_copy_intent(original) or _is_copy_intent(rewritten):
            fallback = _copy_fallback_response(message_id, rewritten, top3)
            if fallback is not None:
                fb_resp, fb_id = fallback
                return _finalize(session_id, message_id, fb_resp, fb_id)
        gen = _generate_faq_answer(rewritten, top3, deadline)
        if gen["status"] == "llm_error":
            return _finalize(session_id, message_id, _transfer_response(
                message_id, session_id, original, rewritten, category_id,
                _resolve_dept_for_category(category_id), [], "retrieval_miss",
                error_type=gen["error_type"], create_ticket=False,
            ))
        entry_by_id = {str(t.get("faq_id", "")).strip(): t for t in top3}
        if gen["status"] != "ok":
            fallback = _copy_fallback_response(message_id, rewritten, top3)
            if fallback is not None:
                fb_resp, fb_id = fallback
                return _finalize(session_id, message_id, fb_resp, fb_id)
            dept = _resolve_dept_for_category(category_id)
            return _finalize(session_id, message_id, _transfer_response(
                message_id, session_id, original, rewritten, category_id, dept,
                top3, "output_audit_failed",
            ))

        sources: List[Dict[str, str]] = []
        seen = set()
        for cid in gen["citation_ids"]:
            entry = entry_by_id.get(cid)
            if not entry:
                continue
            url = str(entry.get("source_url", "")).strip()
            title = str(entry.get("source_title", "")).strip()
            key = (title, url)
            if key in seen:
                continue
            seen.add(key)
            sources.append({"source_title": title, "source_url": url})
        if not sources:
            fallback = _copy_fallback_response(message_id, rewritten, top3)
            if fallback is not None:
                fb_resp, fb_id = fallback
                return _finalize(session_id, message_id, fb_resp, fb_id)
            dept = _resolve_dept_for_category(category_id)
            return _finalize(session_id, message_id, _transfer_response(
                message_id, session_id, original, rewritten, category_id, dept,
                top3, "output_audit_failed",
            ))

        resp = _empty_response(message_id, "answer_with_source")
        resp["answer_text"] = gen["answer"]
        resp["source_list"] = sources
        primary_faq_id = gen["citation_ids"][0] if gen["citation_ids"] else ""
        return _finalize(session_id, message_id, resp, primary_faq_id)

    if level == "expired":
        expired_rows = _find_expired_entries(rewritten, category_id)
        if expired_rows:
            row = expired_rows[0]
            valid_until = str(row.get("valid_until", "")).strip()
            dept = str(row.get("dept_id", "")).strip() or _resolve_dept_for_category(category_id)
            ch_rows = _channel_rows_for_dept(dept)
            if not ch_rows:
                ch_rows = query_channel(category_id)
            notice = (
                f"您咨询的「{str(row.get('question', '')).strip()}」相关政策已过期"
                f"（有效期至 {valid_until}），当前不再适用，请以学校最新发布的通知为准。"
            )
            if ch_rows:
                notice = notice + "\n" + _channel_text(ch_rows) + "\n如需进一步确认，可点击转人工按钮联系我们。"
            else:
                notice = notice + "\n如需进一步确认，可点击转人工按钮联系我们。"
            resp = _empty_response(message_id, "expired_notice")
            resp["expired_notice_text"] = notice
            resp["answer_text"] = notice
            resp["channels"] = [_public_channel(r) for r in ch_rows]
            resp["reason"] = "政策信息已过期"
            return _finalize(session_id, message_id, resp)
        # 理论上不会走到；兜底转人工
        dept = _resolve_dept_for_category(category_id)
        return _finalize(session_id, message_id, _transfer_response(
            message_id, session_id, original, rewritten, category_id, dept,
            top3, "retrieval_miss",
        ))

    # weak / miss 或其它未知 level → F7 渠道兜底
    trigger = "weak_relevance" if level == "weak" else "retrieval_miss"
    loop_res = _run_channel_tool_loop(rewritten, category_id, deadline)
    if loop_res["status"] == "llm_error":
        return _finalize(session_id, message_id, _transfer_response(
            message_id, session_id, original, rewritten, category_id,
            _resolve_dept_for_category(category_id), top3, trigger,
            error_type=loop_res["error_type"], create_ticket=False,
        ))

    rows = [r for r in loop_res.get("rows", []) if isinstance(r, dict)]
    if rows and _channel_valid(rows):
        resp = _empty_response(message_id, "answer_with_source")
        resp["answer_text"] = (
            "知识库暂无该问题的完整条目，以下为对应官方渠道信息：" + "\n" + _channel_text(rows)
        )
        resp["channels"] = [_public_channel(r) for r in rows]
        resp["source_list"] = _channel_source_list(rows)
        resp["reason"] = "仅提供官方渠道信息"
        return _finalize(session_id, message_id, resp)

    dept = _resolve_dept_for_category(category_id)
    resp = _transfer_response(
        message_id, session_id, original, rewritten, category_id, dept,
        top3, trigger,
    )
    resp["reason"] = _TRIGGER_TEXT.get(trigger, "")
    return _finalize(session_id, message_id, resp)


if __name__ == "__main__":
    demo = "什么时候选课？"
    print(json.dumps(handle_user_query(demo, "selftest-session", []), ensure_ascii=False, indent=2))
#（注：内容由AI生成）
