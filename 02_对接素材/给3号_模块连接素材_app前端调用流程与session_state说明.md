# 5号：app.py 前端调用流程与 session_state 说明

## 一、文件与入口

前端入口文件为根目录下的 `app.py`，使用 Streamlit 构建页面，并通过以下导入调用后端统一入口：

```python
from src.tools import handle_user_query
```

页面启动后，`st.set_page_config` 用于设置页面标题和图标，`st.html` 用于插入页面顶部和对话底部的锚点，配合侧边栏按钮实现“返回页面顶部”和“跳到对话底部”。

## 二、session_state 存储内容

前端使用 `st.session_state` 保存会话状态，主要包含以下字段。

### 1. `session_pool`

`session_pool` 是会话池，以随机生成的 `key` 作为会话标识。每个会话包含：

- `name`：会话显示名称，例如“会话 1”“会话 2”；
- `session_id`：传递给后端的会话 ID，使用 UUID 生成；
- `messages`：当前会话的消息列表。

每条消息的基础结构为：

```python
{
    "role": "user" 或 "assistant",
    "content": "消息正文"
}
```

助手消息还可能保存以下结构化字段：

- `message_id`：后端返回的消息标识；
- `action`：后端返回的动作类型；
- `sources`：参考来源列表；
- `channels`：官方渠道列表；
- `ticket_info`：人工工单信息；
- `self_url`：官方自助系统入口；
- `expired_notice_text`：过期政策提示文本；
- `error_type`：错误类型。

### 2. `current_session_key`

`current_session_key` 保存当前正在使用的会话在 `session_pool` 中的键。

新建会话、切换会话后，前端会更新该字段，并通过 `st.rerun()` 重新渲染页面。

### 3. `session_id`

页面渲染时，前端会将当前会话对应的后端会话 ID 写入：

```python
st.session_state.session_id = current_session["session_id"]
```

发起提问时，该字段作为 `session_id` 参数传给后端。

### 4. `messages`

页面渲染时，前端会把当前会话的消息列表同步到：

```python
st.session_state.messages = current_session["messages"]
```

提问完成后，用户消息和助手消息都会追加到当前会话的 `messages` 中，并最终保存回 `session_pool[current_key]["messages"]`。

## 三、新建、切换和清空会话

### 1. 新建会话

点击“新建对话会话”后，前端会遍历 `session_pool` 中已有会话名称，解析“会话 N”中的数字，生成下一个会话编号。

随后创建新的会话键、后端 `session_id` 和初始欢迎消息，并将 `current_session_key` 切换到新会话，最后调用 `st.rerun()` 刷新页面。

### 2. 切换会话

侧边栏使用 `st.radio` 展示所有会话名称。当用户选择的会话与当前会话不同时，前端更新 `current_session_key`，并调用 `st.rerun()` 重新加载对应会话的消息。

### 3. 清空当前会话

点击“清空【当前会话】对话”后，前端将当前会话的消息列表重置为初始欢迎消息，然后调用 `st.rerun()` 刷新页面。该操作不会删除会话本身，只会清空当前会话中的历史消息。

## 四、一次提问的完整流程

用户在 `st.chat_input` 中输入问题后，前端执行以下步骤。

### 1. 空消息校验

如果输入内容去除空格后为空，前端显示：

```text
不能发送空白消息！
```

并调用 `st.stop()` 终止本次处理，不调用后端。

### 2. 保存并展示用户消息

合法输入会先追加到当前会话的消息列表，并在聊天区域中显示用户问题。

### 3. 调用后端统一入口

前端在 `st.spinner("正在思考、检索知识库...")` 状态下调用：

```python
resp = handle_user_query(
    user_input=user_input,
    session_id=st.session_state.session_id,
    history=st.session_state.messages
)
```

其中：

- `user_input` 是用户本次输入的问题；
- `session_id` 是当前会话的后端会话 ID；
- `history` 是调用前的历史消息列表，用于支持多轮对话和上下文补全。

### 4. 错误分支处理

如果后端返回的 `error_type` 非空，前端根据错误类型显示对应提示：

- `auth_failed`：API 认证失败，提示检查 `.env` 配置；
- `timeout`：请求超时；
- `rate_limited`：请求限流；
- `network_error`：网络异常；
- `safety_check_error`：请求校验异常。

错误消息也会保存到当前会话中，但其 `sources`、`channels`、`ticket_info` 和 `self_url` 等字段为空。

### 5. 正常返回处理

如果没有 `error_type`，前端调用 `build_assistant_message(resp)` 将后端返回整理为前端消息结构。

正文显示规则为：

```python
display_content = expired_notice if expired_notice else answer_text
```

也就是说，如果后端返回了专门的过期提示 `expired_notice_text`，前端优先展示该字段；否则展示 `answer_text`。

随后前端依次渲染：

- 回答正文；
- `self_service_url` 对应的自助查询按钮；
- `source_list` 对应的参考来源；
- `channels` 对应的官方渠道；
- `transfer_ticket` 对应的人工工单。

### 6. 保存助手消息

渲染完成后，前端将新的助手消息追加到当前会话的 `messages` 中，使刷新或切换会话后仍能保留对话记录。

## 五、后端字段与前端渲染关系

| 后端字段 | 前端处理方式 |
|---|---|
| `answer_text` | 作为普通回答正文显示；当存在 `expired_notice_text` 时，正文优先使用过期提示。 |
| `expired_notice_text` | 作为过期政策提示正文显示，同时保存在消息结构中。 |
| `source_list` | 传入 `render_sources()`，读取 `source_title` 和 `source_url`，渲染为可点击来源链接。 |
| `channels` | 传入 `render_channels()`，展示部门名称、电话、地点、服务时间、备注和来源链接。 |
| `transfer_ticket` | 传入 `render_ticket()`，展示工单 ID、问题类别、归口部门、转人工原因、创建时间和备注。 |
| `self_service_url` | 通过 `st.link_button()` 渲染“前往自助查询系统”按钮。 |
| `error_type` | 根据错误类型映射为对应的中文错误提示。 |
| `message_id` | 保存到助手消息中，用于后续消息标识或联调排查。 |
| `action` | 保存到助手消息中，用于记录后端动作类型。 |

## 六、来源、渠道和工单的具体展示

### 1. 参考来源

`render_sources()` 遍历 `source_list`，读取：

- `source_title`
- `source_url`

如果链接存在，就将来源标题渲染为 Markdown 链接；如果没有标题，则使用 URL 作为显示文本。

### 2. 官方渠道

`render_channels()` 遍历 `channels`，读取：

- `dept_name`
- `phone`
- `location`
- `service_hours`
- `note`
- `source_title`
- `source_url`

部门名称会渲染为链接或加粗标题，电话、地点、服务时间和备注分别以图标和文本形式展示。

### 3. 人工工单

`render_ticket()` 读取 `transfer_ticket` 中的：

- `ticket_id`
- `category_name`
- `dept_name`
- `trigger_reason_text`
- `created_at`
- `note`

并通过 `st.info()` 展示工单提交成功提示和详细信息。

## 七、Markdown 导出

点击“导出当前对话(.md)”后，前端遍历当前会话的 `messages`，生成 Markdown 文本。

导出内容包括：

- 用户和助手消息；
- 参考来源标题及链接；
- 官方渠道的部门、电话、地点、服务时间、备注和来源；
- 人工工单的工单 ID、类别、归口部门、原因和创建时间。

最后通过 `st.download_button()` 下载为 `chat_record.md`。

## 八、剩余时间的计算与传递

当前 `app.py` 没有实现前端倒计时、剩余等待时间计算或超时时间传递。

前端只负责：

- 显示“正在思考、检索知识库...”的等待状态；
- 等待 `handle_user_query()` 返回；
- 根据 `error_type` 显示超时、网络异常、限流或认证失败等提示。

超时控制、模型请求超时和相关错误判定由后端及模型调用层处理。若后续需要在页面显示预计等待时间，需要后端先返回明确的超时状态、剩余时间或错误类型，再由前端展示，不能由前端自行猜测。

## 九、前端与后端的职责边界

前端负责：

- 页面布局和交互；
- 会话创建、切换、清空和状态保存；
- 用户输入校验；
- 历史消息传递；
- 回答、来源、渠道、工单、自助入口和错误信息渲染；
- Markdown 对话导出。

前端不负责：

- 知识库检索；
- 问题改写；
- 工具选择；
- Agent 决策；
- 安全拦截判定；
- 工单生成；
- 来源核验；
- 模型调用和超时计算。

这些逻辑由 `src/tools.py`、`src/rag.py`、`src/llm_client.py` 等后端模块实现。