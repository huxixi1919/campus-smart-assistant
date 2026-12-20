import streamlit as st
import uuid
from src.tools import handle_user_query

st.set_page_config(page_title="校园智能客服", page_icon="🎓")
st.title("🎓 校园智能客服")
st.caption("5号前端界面｜完整P0版本，遵循需求v2.3")

# 会话唯一ID，传给后端用于工单、会话记录
if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())

# 初始化聊天历史
if "messages" not in st.session_state:
    st.session_state.messages = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]

# 清空对话按钮（P0）
if st.button("🗑️ 清空对话"):
    st.session_state.messages = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]
    st.rerun()

# 渲染历史消息
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        # 自助入口按钮 self_service_only
        if msg.get("self_url"):
            st.link_button("🔗 前往自助查询系统", msg["self_url"])
        # 渲染参考来源链接
        if msg.get("sources"):
            st.markdown("**📎 参考来源：**")
            for s in msg["sources"]:
                title = s.get("source_title", "")
                url = s.get("source_url", "")
                if url:
                    st.markdown(f"- [{title}]({url})")
        # 渲染人工工单提示
        if msg.get("ticket_info"):
            tk = msg["ticket_info"]
            st.info(f"📋 已为你提交人工工单 | 工单ID：{tk.get('ticket_id','')}，原因：{tk.get('trigger_reason_text','')}")

# 用户输入框
user_input = st.chat_input("在这里输入你的校园相关问题：")
if user_input:
    # 拦截空白输入（P0防护）
    if not user_input.strip():
        st.warning("不能发送空白消息！")
        st.stop()

    # 保存用户消息
    st.session_state.messages.append({"role": "user", "content": user_input})
    with st.chat_message("user"):
        st.markdown(user_input)

    with st.chat_message("assistant"):
        with st.spinner("正在思考、检索知识库..."):
            resp = handle_user_query(
                user_input=user_input,
                session_id=st.session_state.session_id,
                history=st.session_state.messages
            )
            error_type = resp.get("error_type", "")
            # 底层异常处理
            if error_type:
                err_map = {
                    "auth_failed": "🔐 API认证失败，请检查根目录.env文件配置",
                    "timeout": "⏱️ 请求超时，请稍后重试",
                    "rate_limited": "🚫 请求限流，请稍等一会再提问",
                    "network_error": "🌐 网络异常，连接大模型失败",
                    "safety_check_error": "⚠️ 请求校验异常，请稍后重试或转人工"
                }
                tip = err_map.get(error_type, f"未知错误：{error_type}")
                st.error(tip)
                st.session_state.messages.append({"role": "assistant", "content": tip})
            else:
                answer_text = resp.get("answer_text", "")
                source_list = resp.get("source_list", [])
                transfer_ticket = resp.get("transfer_ticket")
                self_service_url = resp.get("self_service_url", "").strip()

                st.markdown(answer_text)
                new_msg = {
                    "role": "assistant",
                    "content": answer_text,
                    "sources": source_list,
                    "ticket_info": transfer_ticket,
                    "self_url": self_service_url if self_service_url else None
                }
                # 渲染自助入口按钮（P0 self_service_only）
                if self_service_url:
                    st.link_button("🔗 前往自助查询系统", self_service_url)
                # 渲染来源链接
                if source_list:
                    st.markdown("**📎 参考来源：**")
                    for s in source_list:
                        title = s.get("source_title", "")
                        url = s.get("source_url", "")
                        if url:
                            st.markdown(f"- [{title}]({url})")
                # 渲染工单
                if transfer_ticket:
                    st.info(f"📋 已为你提交人工工单 | 工单ID：{transfer_ticket.get('ticket_id','')}，原因：{transfer_ticket.get('trigger_reason_text','')}")

                st.session_state.messages.append(new_msg)
