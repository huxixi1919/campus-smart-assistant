import os
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
import streamlit as st

# 定位项目根目录，读取根目录的.env
ROOT_DIR = Path(__file__).parent.parent
load_dotenv(ROOT_DIR / ".env")

client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL")
)
model_name = os.getenv("MODEL_NAME")

st.set_page_config(page_title="校园智能客服", page_icon="🎓")
st.title("🎓 校园智能客服")
st.caption("5号前端界面，对接大模型对话")

if "messages" not in st.session_state:
    st.session_state.messages = [
        {"role": "assistant", "content": "你好！我是校园智能助手，有什么校园相关问题可以问我。"}
    ]

# 绘制历史对话
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.write(msg["content"])

user_prompt = st.chat_input("在这里输入你的问题：")
if user_prompt:
    st.session_state.messages.append({"role": "user", "content": user_prompt})
    with st.chat_message("user"):
        st.write(user_prompt)

    with st.chat_message("assistant"):
        with st.spinner("正在思考……"):
            res = client.chat.completions.create(
                model=model_name,
                messages=st.session_state.messages
            )
            answer = res.choices[0].message.content
            st.write(answer)
    st.session_state.messages.append({"role": "assistant", "content": answer})
