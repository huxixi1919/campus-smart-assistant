# -*- coding: utf-8 -*-
"""
2 号 llm_client 自测脚本（临时文件，测完删除）
覆盖：chat / rewrite_query / embed_texts / 超时预算 / Mock 模式 / 返回契约
"""
import os
import time
from dataclasses import fields

from src.llm_client import (
    chat,
    rewrite_query,
    embed_texts,
    LLMResult,
    RewriteResult,
)

ALLOWED_ERRORS = {"", "rate_limited", "timeout", "auth_failed", "network_error"}


def check(cond, msg):
    print(("✅ " if cond else "❌ ") + msg)
    if not cond:
        raise AssertionError(msg)


def test_chat_normal():
    print("\n=== 1. chat 正常调用 ===")
    r = chat([{"role": "user", "content": "请用一句话介绍你自己"}], timeout=8.0)
    print("error_type:", repr(r.error_type))
    print("content_len:", len(r.content))
    print("tool_calls:", r.tool_calls)
    print("usage:", r.usage)

    # 契约：LLMResult 只有四个字段
    names = {f.name for f in fields(LLMResult)}
    check(names == {"content", "tool_calls", "usage", "error_type"}, "LLMResult 字段严格四字段")
    check(r.error_type in ALLOWED_ERRORS, "error_type 在允许枚举内")
    check(r.error_type == "", f"真实调用成功（error_type={r.error_type}）")
    check(isinstance(r.content, str) and len(r.content.strip()) > 0, "content 非空字符串")
    check(isinstance(r.tool_calls, list), "tool_calls 为 list")
    check(isinstance(r.usage, dict), "usage 为 dict")
    return r


def test_chat_budget():
    print("\n=== 2. chat 预算不足直接超时 ===")
    start = time.time()
    r = chat([{"role": "user", "content": "你好"}], timeout=0.5)
    cost = time.time() - start
    print(f"耗时: {cost:.3f}s, error_type: {r.error_type!r}")
    check(r.error_type == "timeout", "timeout<1s 返回 error_type=timeout")
    check(cost < 1.5, "预算不足时没有实际发起长请求")
    check(r.content == "", "降级返回不编造内容")


def test_rewrite():
    print("\n=== 3. rewrite_query 多轮补全 ===")
    history = [
        {"role": "user", "content": "退补选什么时候开始？"},
        {"role": "assistant", "content": "退补选一般在新学期第一周。"},
    ]
    r = rewrite_query("那截止到什么时候？", history)
    print("rewritten:", r.rewritten)
    print("fallback:", r.fallback, "error_type:", repr(r.error_type))

    check(isinstance(r, RewriteResult), "返回 RewriteResult")
    check(isinstance(r.rewritten, str) and len(r.rewritten.strip()) > 0, "rewritten 非空")
    if r.fallback:
        check(r.rewritten == "那截止到什么时候？", "fallback 时必须原样返回原问题")
        print("⚠️ 本次 rewrite 走了降级，检查网络/余额；降级逻辑本身符合需求")
    else:
        # 不要求字面完全一致，但应补全出“退补选/截止”等意图
        check(
            ("退补选" in r.rewritten) or ("截止" in r.rewritten),
            "rewritten 已补全上下文意图（含退补选或截止）",
        )

    # 无历史也应正常返回
    r2 = rewrite_query("我想问一下成绩复核怎么办理", [])
    print("无历史 rewritten:", r2.rewritten, "fallback:", r2.fallback)
    check(len(r2.rewritten.strip()) > 0, "无历史时也能返回问句")
    if r2.fallback:
        check(r2.rewritten == "我想问一下成绩复核怎么办理", "无历史 fallback 原样返回")

    # 历史超过 5 轮也只取最近
    long_history = []
    for i in range(8):
        long_history.append({"role": "user", "content": f"历史问题{i}"})
        long_history.append({"role": "assistant", "content": f"历史回答{i}"})
    r3 = rewrite_query("那这个怎么办？", long_history, max_turns=5)
    print("长历史 rewritten:", r3.rewritten, "fallback:", r3.fallback)
    check(len(r3.rewritten.strip()) > 0, "长历史截断后仍能返回")


def test_embed():
    print("\n=== 4. embed_texts 向量调用 ===")
    texts = ["校园卡怎么补办？", "", "图书馆开放时间"]
    vecs = embed_texts(texts, timeout=8.0)
    print("向量数量:", len(vecs), "维度:", len(vecs[0]) if vecs else 0)
    check(len(vecs) == len(texts), "返回数量与输入数量一致")
    check(all(isinstance(v, list) and len(v) > 0 for v in vecs), "每条都是非空向量")
    check(len(vecs[0]) == 1024, f"向量维度为 1024（实际 {len(vecs[0])}）")
    check(all(isinstance(x, float) for x in vecs[0][:5]), "向量元素为 float")


def test_mock_mode():
    print("\n=== 5. Mock 模式（进程内临时模拟） ===")
    old = os.environ.get("LLM_MOCK")
    os.environ["LLM_MOCK"] = "1"
    try:
        r = chat([{"role": "user", "content": "你好"}], timeout=8.0)
        print("mock content:", r.content)
        check(r.error_type == "", "Mock chat error_type 为空")
        check("MOCK" in r.content, "Mock chat 返回固定假数据")

        rr = rewrite_query("那什么时候截止？", [{"role": "user", "content": "退补选"}])
        print("mock rewrite:", rr.rewritten, "fallback:", rr.fallback)
        check(rr.fallback is True, "Mock rewrite fallback=True")
        check(rr.rewritten == "那什么时候截止？", "Mock rewrite 原样返回")
        check(rr.error_type == "mock", "Mock rewrite error_type=mock")
        rr_to = rewrite_query("那截止到什么时候？", [{"role": "user", "content": "退补选"}], timeout=0.5)
        check(rr_to.fallback is True and rr_to.error_type == "timeout", "rewrite timeout<1 直接 fallback")

        vecs = embed_texts(["a", "b"])
        print("mock embedding count:", len(vecs), "dim:", len(vecs[0]))
        check(len(vecs) == 2 and len(vecs[0]) == 1024, "Mock 向量数量与维度正确")
    finally:
        if old is None:
            os.environ.pop("LLM_MOCK", None)
        else:
            os.environ["LLM_MOCK"] = old


def test_bad_config():
    print("\n=== 6. 配置缺失 / 错误映射 ===")
    old_key = os.environ.get("API_KEY")
    os.environ["API_KEY"] = ""
    try:
        r = chat([{"role": "user", "content": "你好"}], timeout=8.0)
        print("缺 Key error_type:", r.error_type)
        check(r.error_type == "auth_failed", "缺少 API_KEY 返回 auth_failed")
    finally:
        if old_key is None:
            os.environ.pop("API_KEY", None)
        else:
            os.environ["API_KEY"] = old_key


if __name__ == "__main__":
    test_chat_budget()
    test_mock_mode()
    test_bad_config()
    test_chat_normal()
    test_rewrite()
    test_embed()
    print("\n🎉 全部测试通过")