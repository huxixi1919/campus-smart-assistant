# minimal_test.py 通义千问最小调用示例（含对话与向量双测试）
import os
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI

# 固定加载当前目录下的 .env 文件
load_dotenv(dotenv_path=Path(__file__).with_name(".env"))

# 读取环境变量
api_key = os.getenv("API_KEY")
base_url = os.getenv("BASE_URL")
model_name = os.getenv("MODEL_NAME")
embedding_model = os.getenv("EMBEDDING_MODEL")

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
    print(f"对话模型: {model_name}")
    print(f"向量模型: {embedding_model}")
    print(f"API_KEY: 已读取（长度 {len(api_key)}）")  # 安全起见，不打印任何片段
    print("-" * 30)
    
    # 1. 测试对话模型
    print("1. 正在请求【对话模型】，请稍候...")
    try:
        resp = client.chat.completions.create(
            model=model_name,
            messages=[{"role": "user", "content": "请用一句话自我介绍"}],
            temperature=0.7,
            timeout=30
        )
        print("✅ 对话调用成功，模型返回：")
        print(resp.choices[0].message.content)
    except Exception as err:
        print(f"❌ 对话 API 调用出错：{err}")
        print("排查方向：密钥错误、对话模型ID错误、网络、额度/实名问题")

    print("-" * 30)

    # 2. 测试向量模型（为了后续 RAG 语义检索）
    if embedding_model:
        print("2. 正在请求【向量模型】，请稍候...")
        try:
            emb_resp = client.embeddings.create(
                model=embedding_model,
                input="校园网密码怎么重置",
                encoding_format="float"
            )
            dim = len(emb_resp.data[0].embedding)
            print(f"✅ 向量调用成功，返回向量维度：{dim}")
        except Exception as err:
            print(f"❌ 向量 API 调用出错：{err}")
            print("排查方向：向量模型ID错误、网络问题")
    else:
        print("⚠️ 未配置 EMBEDDING_MODEL，跳过向量测试。若需开发 RAG 请补全该字段。")

    print("\n=== 测试结束 ===")