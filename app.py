import streamlit as st
from src.llm_client import chat, LLMResult

st.set_page_config(page_title="校园智能客服", page_icon="🎓")
st.title("🎓 校园智能客服")
st.caption("5号前端界面，统一调用llm_client接口，符合项目契约")

# 初始化会话历史
if "messages" not in st.session_state:
    st.session_state.messages = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]

# 放清空按钮
if st.button("🗑️ 清空对话"):
    st.session_state.messages = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]
    st.rerun()

# 渲染历史对话
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

# 接收用户输入
user_input = st.chat_input("在这里输入你的问题：")
if user_input:
    # 加入用户消息
    st.session_state.messages.append({"role": "user", "content": user_input})
    with st.chat_message("user"):
        st.markdown(user_input)

    # 加载loading
    with st.chat_message("assistant"):
        with st.spinner("正在思考中..."):
            res: LLMResult = chat(
                messages=st.session_state.messages,
                timeout=8.0
            )
            # 错误分支判断
            if res.error_type:
                err_map = {
                    "auth_failed": "🔐 认证失败，请检查API密钥和配置",
                    "timeout": "⏱️ 请求超时，请稍后重试",
                    "rate_limited": "🚫 请求限流了，等一会再提问",
                    "network_error": "🌐 网络异常，连接大模型失败"
                }
                tip = err_map.get(res.error_type, f"未知错误：{res.error_type}")
                st.error(tip)
                st.session_state.messages.append({"role": "assistant", "content": tip})
            else:
                st.markdown(res.content)
                st.session_state.messages.append({"role": "assistant", "content": res.content})
