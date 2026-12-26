import os
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
client = OpenAI(
    api_key=os.getenv("API_KEY"),
    base_url=os.getenv("BASE_URL")
)

embedding_model = os.getenv("EMBEDDING_MODEL")
print(f"正在测试向量模型: {embedding_model} ...")

try:
    # 尝试调用 Embedding 接口
    resp = client.embeddings.create(
        model=embedding_model,
        input="请问图书馆怎么预约研讨间？",
        encoding_format="float"
    )
    # 如果成功，打印向量维度
    dimension = len(resp.data[0].embedding)
    print(f"✅ 测试成功！返回向量维度: {dimension}")
except Exception as e:
    print(f"❌ 测试失败，报错信息: {e}")