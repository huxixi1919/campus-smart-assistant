import streamlit as st
import uuid
from src.tools import handle_user_query

st.set_page_config(page_title="校园智能客服", page_icon="🎓")
st.html('<div id="top"></div>')

# ========== 会话状态初始化 ==========
if "session_pool" not in st.session_state:
    first_id = str(uuid.uuid4())
    st.session_state.session_pool = {
        first_id: {
            "name": "会话 1",
            "session_id": str(uuid.uuid4()),
            "messages": [
                {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
            ]
        }
    }
    st.session_state.current_session_key = first_id

# ========== 侧边栏 ==========
with st.sidebar:
    st.header("🎓 校园智能客服")
    st.markdown("""
    本系统为校园智能问答助手
    - ✅ 校园政策FAQ查询（附带参考来源）
    - ✅ 个人信息类跳转自助系统
    - ✅ 无法回答场景可转人工工单
    - ✅ 安全内容拦截、异常错误提示
    """)
    st.divider()

    # 两个跳转按钮，紧挨着，间距变小，去掉多余margin
    st.markdown("""
    <a href="#top" style="display:block;width:100%;text-align:center;padding:6px;border:1px solid #ccc;border-radius:6px;text-decoration:none;color:black;margin:0 0 4px 0;">⬆️ 返回页面顶部</a>
    <a href="#chat-bottom-anchor" style="display:block;width:100%;text-align:center;padding:6px;border:1px solid #ccc;border-radius:6px;text-decoration:none;color:black;margin:0;">⬇️ 跳到对话底部</a>
    """, unsafe_allow_html=True)
    st.divider()

    # 新建按钮，这里直接生成，生成完立刻切过去 + rerun，点一下立刻出现
    if st.button("➕ 新建对话会话"):
        exist_nums = []
        for item in st.session_state.session_pool.values():
            try:
                num = int(item["name"].replace("会话 ", ""))
                exist_nums.append(num)
            except Exception:
                pass
        new_num = max(exist_nums) + 1 if exist_nums else 1
        new_key = str(uuid.uuid4())
        st.session_state.session_pool[new_key] = {
            "name": f"会话 {new_num}",
            "session_id": str(uuid.uuid4()),
            "messages": [
                {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
            ]
        }
        st.session_state.current_session_key = new_key
        st.rerun()  # 重点：新建完成直接刷新页面，马上看到新会话

    # 紧贴切换会话，无多余分隔线
    session_names = {k: v["name"] for k, v in st.session_state.session_pool.items()}
    selected_key = st.radio("切换会话", options=list(session_names.keys()), format_func=lambda k: session_names[k])
    if selected_key != st.session_state.current_session_key:
        st.session_state.current_session_key = selected_key
        st.rerun()


current_key = st.session_state.current_session_key
current_session = st.session_state.session_pool[current_key]
st.session_state.session_id = current_session["session_id"]
st.session_state.messages = current_session["messages"]

# ========== 主页面 ==========
st.title("🎓 校园智能客服")
st.caption("5号前端界面｜P0+P1+P2完整版本，遵循需求v2.3")

# 导出按钮
export_text = "# 校园客服对话记录\n\n"
for msg in st.session_state.messages:
    role_txt = "👤 用户" if msg["role"] == "user" else "🤖 助手"
    export_text += f"## {role_txt}\n{msg['content']}\n\n"

    if msg.get("sources"):
        export_text += "**参考来源：**\n"
        for source in msg["sources"]:
            title = source.get("source_title", "")
            url = source.get("source_url", "")
            if url:
                export_text += f"- [{title}]({url})\n"
        export_text += "\n"

    if msg.get("channels"):
        export_text += "**官方渠道：**\n"
        for channel in msg["channels"]:
            dept_name = channel.get("dept_name", "")
            phone = channel.get("phone", "")
            location = channel.get("location", "")
            service_hours = channel.get("service_hours", "")
            note = channel.get("note", "")
            source_title = channel.get("source_title", "")
            source_url = channel.get("source_url", "")

            line = f"- {dept_name}".strip()
            details = []
            if phone:
                details.append(f"电话：{phone}")
            if location:
                details.append(f"地点：{location}")
            if service_hours:
                details.append(f"服务时间：{service_hours}")
            if note:
                details.append(f"备注：{note}")
            if details:
                line += "（" + "；".join(details) + "）"
            if source_url:
                line += f" [来源]({source_url})"
            export_text += line + "\n"
        export_text += "\n"

    if msg.get("ticket_info"):
        ticket = msg["ticket_info"]
        export_text += (
            f"**人工工单：** 工单ID：{ticket.get('ticket_id', '')}；"
            f"类别：{ticket.get('category_name', '')}；"
            f"归口部门：{ticket.get('dept_name', '')}；"
            f"原因：{ticket.get('trigger_reason_text', '')}；"
            f"创建时间：{ticket.get('created_at', '')}\n\n"
        )

st.download_button(
    label="💾 导出当前对话(.md)",
    data=export_text,
    file_name="chat_record.md",
    mime="text/markdown"
)
st.divider()

# 清空会话
if st.button("🗑️ 清空【当前会话】对话"):
    st.session_state.session_pool[current_key]["messages"] = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]
    st.rerun()


def render_sources(sources):
    """渲染参考来源。"""
    if not sources:
        return
    st.markdown("**📎 参考来源：**")
    for source in sources:
        title = source.get("source_title", "")
        url = source.get("source_url", "")
        if url:
            display_title = title or url
            st.markdown(f"- [{display_title}]({url})")


def render_channels(channels):
    """渲染官方渠道信息。"""
    if not channels:
        return

    st.markdown("**🏫 官方渠道：**")
    for channel in channels:
        dept_name = channel.get("dept_name", "")
        phone = channel.get("phone", "")
        location = channel.get("location", "")
        service_hours = channel.get("service_hours", "")
        note = channel.get("note", "")
        source_title = channel.get("source_title", "")
        source_url = channel.get("source_url", "")

        parts = []
        if phone:
            parts.append(f"📞 {phone}")
        if location:
            parts.append(f"📍 {location}")
        if service_hours:
            parts.append(f"🕒 {service_hours}")
        if note:
            parts.append(f"📝 {note}")

        title = dept_name or "官方渠道"
        if source_url:
            st.markdown(f"**[{title}]({source_url})**")
        else:
            st.markdown(f"**{title}**")

        if parts:
            st.markdown("　".join(parts))

        if source_title and source_url:
            st.caption(f"来源：{source_title}")


def render_ticket(ticket):
    """渲染人工工单完整信息。"""
    if not ticket:
        return

    ticket_id = ticket.get("ticket_id", "")
    category_name = ticket.get("category_name", "")
    dept_name = ticket.get("dept_name", "")
    reason = ticket.get("trigger_reason_text", "")
    created_at = ticket.get("created_at", "")
    note = ticket.get("note", "")

    st.info(
        f"📋 已为你提交人工工单\n\n"
        f"- 工单ID：{ticket_id}\n"
        f"- 问题类别：{category_name}\n"
        f"- 归口部门：{dept_name}\n"
        f"- 转人工原因：{reason}\n"
        f"- 创建时间：{created_at}"
    )

    if note:
        st.caption(f"备注：{note}")


def build_assistant_message(resp, fallback_content=""):
    """把后端返回整理成前端需要保存的消息结构。"""
    answer_text = resp.get("answer_text", "") or fallback_content
    expired_notice = resp.get("expired_notice_text", "") or ""

    # 过期提示优先使用专门字段；若该字段为空，仍保留 answer_text。
    display_content = expired_notice if expired_notice else answer_text

    return {
        "role": "assistant",
        "content": display_content,
        "message_id": resp.get("message_id", ""),
        "action": resp.get("action", ""),
        "sources": resp.get("source_list", []) or [],
        "channels": resp.get("channels", []) or [],
        "ticket_info": resp.get("transfer_ticket"),
        "self_url": resp.get("self_service_url", "").strip() or None,
        "expired_notice_text": expired_notice,
        "error_type": resp.get("error_type", "")
    }


# 渲染消息
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

        if msg.get("self_url"):
            st.link_button("🔗 前往自助查询系统", msg["self_url"])

        render_sources(msg.get("sources"))
        render_channels(msg.get("channels"))
        render_ticket(msg.get("ticket_info"))

st.html('<div id="chat-bottom-anchor"></div>')

# 输入框
user_input = st.chat_input("在这里输入你的校园相关问题：")
if user_input:
    if not user_input.strip():
        st.warning("不能发送空白消息！")
        st.stop()

    st.session_state.session_pool[current_key]["messages"].append({"role": "user", "content": user_input})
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

                new_msg = {
                    "role": "assistant",
                    "content": tip,
                    "message_id": resp.get("message_id", ""),
                    "action": resp.get("action", ""),
                    "sources": [],
                    "channels": [],
                    "ticket_info": None,
                    "self_url": None,
                    "expired_notice_text": "",
                    "error_type": error_type
                }
            else:
                new_msg = build_assistant_message(resp)

                st.markdown(new_msg["content"])

                if new_msg["self_url"]:
                    st.link_button("🔗 前往自助查询系统", new_msg["self_url"])

                render_sources(new_msg["sources"])
                render_channels(new_msg["channels"])
                render_ticket(new_msg["ticket_info"])

            st.session_state.session_pool[current_key]["messages"].append(new_msg)
