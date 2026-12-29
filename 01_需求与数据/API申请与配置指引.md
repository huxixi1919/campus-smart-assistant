# 通义千问 MaaS API 申请与环境配置指引

> 项目：校园智能助手 ｜ 角色：2 号（后端与模型接入）
> 任务目标：每位组员独立完成账号申请、密钥创建、本地环境配置，运行最小示例代码跑通大模型调用。
> ⚠️ 重要规则：**每个人必须申请属于自己的 API-Key，严禁多人共用同一个密钥；真实密钥文件 `.env` 禁止上传至 GitHub 仓库（写进代码或压缩包会扣分且密钥作废）。**

## 一、平台账号准备

> 📍 **两个地址别搞混**：
>
> - **控制台**（注册、建 Key、看模型 / 额度 / 文档）：`https://platform.qianwenai.com`
> - **API 接口地址**（写进 `.env` 的 `BASE_URL`，代码实际调用）：`https://maas.qianwenaiapi.com/compatible-mode/v1`
>   按量付费密钥必须配上面这个兼容模式地址；与 Token Plan 的 `sk-sp-` 密钥 / 地址**不可混用**，否则会 401 / 403 鉴权失败。

1. 访问千问 AI 平台控制台 `https://platform.qianwenai.com`，完成账号注册，**必须完成实名认证**——未实名认证接口会调用失败。
2. 进入左侧「API Keys」页面（直达 `https://platform.qianwenai.com/home/api-keys`），点击「创建 API Key」，创建**按量付费类型**的密钥，前缀为 `sk-ws-`（早期创建的 Key 可能是 `sk-` 开头，也属于按量付费、可正常使用）。

> ❗ 不要使用套餐 / Token Plan 类型（`sk-sp-` 开头）的密钥，它必须配专属地址，与本项目的兼容模式 `BASE_URL` 不兼容。
> ⚠️ 密钥生成弹窗只会展示一次完整密钥，请立刻复制保存，关闭弹窗后无法再次查看完整密钥。

> **与项目后续开发的关系**：这一步只验证「对话补全」能通。本项目方案一后续还会用同一把 Key 调用**工具调用（Function Calling）**——`qwen3.8-flash` 已支持该能力；若启用语义检索，会另用平台的**向量（Embedding）模型**（模型 ID 与对话模型不同，届时由 2 号统一配置）。如遇 `model not support` / `404`，及时告知 2 号。

## 二、本地项目配置步骤

1. 从项目 GitHub 仓库根目录下载模板文件 **`.env.example`**。
2. 将该文件复制一份，重命名为 **`.env`**（文件名开头是英文小数点，没有后缀）。
3. 用记事本 / VS Code 打开 `.env`，**只修改 `API_KEY` 那一行双引号内的占位内容**；`BASE_URL` `MODEL_NAME` 和`EMBEDDING_MODEL`保持模板默认值，不要改动：

```env
API_KEY="在此处粘贴你的 sk-ws- 开头密钥"
BASE_URL="https://maas.qianwenaiapi.com/compatible-mode/v1"
MODEL_NAME="qwen3.8-flash"
EMBEDDING_MODEL="qwen3.7-text-embedding-flash"
```



> 模型名以平台「模型列表」中实际可调用的 ID 为准（官方模型清单：<https://platform.qianwenai.com/docs/developer-guides/getting-started/text-generation-models> ）；若平台调整了模型名，以仓库 `.env.example` 最新版本为准，不要自行猜测旧版本号（如 `qwen-turbo`）。

4. 文件保存：编码格式选 **UTF-8**；文件名必须是 `.env`，千万不要存成 `.env.txt`。

> Windows 记事本另存为：保存类型选【所有文件】，编码下拉选 UTF-8。

## 三、安装项目依赖包

**先确认 Python 版本**：执行 `python --version`，要求 **3.9 \~ 3.12**（3.8 及以下、3.13+ 可能与 openai SDK 不兼容）。若版本不对，先用 Anaconda 新建一个 3.10 环境：`conda create -n campus python=3.10`，再 `conda activate campus`。

打开 **Anaconda Prompt**，保持在 `(base)` 或你新建的环境中，执行下面命令安装依赖（固定版本，避免新版 SDK 接口变动导致示例跑不通）：

```
pip install "python-dotenv==1.0.1" "openai>=1.40,<2"
```

> 国内网络下 pip 安装慢或报错，可加清华镜像：
> `pip install -i https://pypi.tuna.tsinghua.edu.cn/simple "python-dotenv==1.0.1" "openai>=1.40,<2"`
> 验证安装成功：执行 `python -c "import dotenv, openai; print('ok', openai.__version__)"`，能打印版本号即正常。

## 四、运行最小可运行测试示例

1. 将 `minimal_test.py` 和你刚刚新建的 `.env` 放在**同一个文件夹内**。
2. 在 Anaconda Prompt 中用 `cd` 命令切换进入该文件夹。
3. 执行测试脚本：

```
python minimal_test.py
```

### ✅ 运行成功判定

控制台输出 `✅ 调用成功，模型返回`，并打印出大模型回复的文字内容，代表 API 全部配置完成。预期输出大致如下（模型回复内容每次不同，Key 部分只显示前 15 位）：

```
=== 配置读取成功 ===
BASE_URL: https://maas.qianwenaiapi.com/compatible-mode/v1
对话模型: qwen3.8-flash
向量模型: qwen3.7-text-embedding-flash
API_KEY: 已读取（长度 35）
------------------------------
1. 正在请求【对话模型】，请稍候...
✅ 对话调用成功，模型返回：
我是通义千问，由阿里云开发的人工智能助手……
------------------------------
2. 正在请求【向量模型】，请稍候...
✅ 向量调用成功，返回向量维度：1024

=== 测试结束 ===
```

<br />

### ❌ 常见错误排查

| 报错现象                  | 排查方案                                                                                                       |
| --------------------- | ---------------------------------------------------------------------------------------------------------- |
| ❌ 读取配置失败              | 检查文件不是 `.env.txt` 后缀；文件编码为 UTF-8；确认 `.env` 与 py 脚本在同一目录                                                    |
| 404 Model not exist   | 模型 ID 必须小写且与平台列表一致：`qwen3.8-flash`，向量模型为 `qwen3.7-text-embedding-flash`，不要写旧版本，不要多空格                                               |
| 认证失败、401 / 403        | 密钥复制时混入换行 / 空格；确认是 `sk-ws-`（或 `sk-`）按量付费密钥，且 `BASE_URL` 用的是兼容模式地址——按量密钥与 Token Plan 的 `sk-sp-` 密钥 / 地址不可混用 |
| 接口调用被拒绝               | 确认账号完成实名认证；前往平台权益页面查看剩余免费额度                                                                                |
| 连接超时 / Read timed out | 检查校园网或代理是否拦截；稍后重试；高峰期平台可能限流                                                                                |
| 429 Too Many Requests | 触发限流，降低调用频率或稍后再试；确认免费额度未用尽                                                                                 |
| SSL / 证书错误            | 系统时间不对，或开启了抓包代理 / VPN，关闭后重试                                                                                |
| `pip` 安装失败 / 找不到包     | 换国内镜像；用 `where python` 确认 pip 对应的是正确的 Python                                                               |
| `python` 不是内部或外部命令    | 没在 Anaconda Prompt 的 base 环境，或 Python 未加入 PATH，改用 Anaconda Prompt                                          |

## 五、安全规范

1. 本地真实配置文件 `.env` **绝对不能上传到 GitHub**，仓库 `.gitignore` 已配置忽略该文件。提交前可用 `git status` 确认 `.env` 未被追踪。
2. 仓库根目录只允许提交模板文件 `.env.example`，该文件只存放占位文本，**禁止填写真实密钥**。
3. 建议在平台开启【免费额度用尽即停】，防止意外产生费用。
4. 不要把完整密钥直接发送到微信群、聊天框，防止密钥泄露；分享截图时务必隐去完整 Key。
5. **密钥泄露应急**：若怀疑 Key 已泄露（误发到群里、截图露出完整 Key、电脑外借等），立即到控制台「API Keys」页面删除该 Key 并重建——删除后旧 Key 即刻失效，再把新 Key 更新到本地 `.env`。

## 六、交付节点说明

> 文档存放路径：仓库目录 `01_需求与数据/API申请与配置指引.md`（属于过程文件，12.30 开发完成后统一删除，不进入最终代码压缩包）
> 配套文件：同目录下 `minimal_test.py`（过程文件，随本指引 12.30 删除）；根目录 `.env.example`（最终包内容，只含占位值，不删）
> 节点：**12.09 完成，全体组员自行配置并跑通测试脚本**
>
> **2 号交付前自查**：① `.env.example` 和本指引中均无真实密钥（只允许占位文本）；② `minimal_test.py` 配好 `.env` 后能跑出 `✅ 调用成功`；③ 全员跑通反馈已收齐。
