# minimal_test.py 通义千问最小调用示例
from dotenv import load_dotenv
import os
from openai import OpenAI

# 加载本地 .env 配置
load_dotenv()

# 读取环境变量
api_key = os.getenv("API_KEY")
base_url = os.getenv("BASE_URL")
model_name = os.getenv("MODEL_NAME")

# 校验配置是否读取成功
if not api_key or not base_url or not model_name:
    print("❌ 读取配置失败！请确认：")
    print("1. 项目目录存在 .env 文件")
    print("2. .env 文件复制自 .env.example，已替换占位内容")
    exit(-1)

# 实例化客户端
client = OpenAI(
    api_key=api_key,
    base_url=base_url
)

if __name__ == "__main__":
    print("=== 配置读取成功 ===")
    print(f"BASE_URL: {base_url}")
    print(f"MODEL: {model_name}")
    print(f"API_KEY(部分): {api_key[:15]}......")
    print("\n正在请求模型，请稍候...")
    try:
        resp = client.chat.completions.create(
            model=model_name,
            messages=[
                {"role":"user","content":"请用一句话自我介绍"}
            ],
            temperature=0.7,
            timeout=30  # 超时秒数；网络慢时避免长时间无响应，超时会被下方 except 捕获
        )
        answer = resp.choices[0].message.content
        print("\n✅ 调用成功，模型返回：")
        print(answer)

    except Exception as err:
        print(f"\n❌ API调用出错：{err}")
        print("排查方向：密钥错误、模型ID错误、网络、额度/实名问题")
