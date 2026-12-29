from dotenv import load_dotenv
import os
from openai import OpenAI

# 加载 .env
load_dotenv()

api_key = os.getenv("LLM_API_KEY")
base_url = os.getenv("LLM_BASE_URL")
model_name = os.getenv("LLM_MODEL")

print("=== 读取到的配置 ===")
print("API_KEY:", api_key[:20] + "......" if api_key else "未读取到！")
print("BASE_URL:", base_url)
print("MODEL:", model_name)

if not api_key or not base_url or not model_name:
    print("\n❌ 配置缺失，请检查 .env 文件！")
else:
    print("\n✅ 配置读取成功，开始调用测试...")
    client = OpenAI(api_key=api_key, base_url=base_url)
    resp = client.chat.completions.create(
        model=model_name,
        messages=[{"role": "user", "content": "你好，一句话介绍自己"}]
    )
    print("模型返回：", resp.choices[0].message.content)
