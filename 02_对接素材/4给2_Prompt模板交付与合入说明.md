# 4 号给 2 号：接口确认和 Prompt 模板交付

12.16 到 12.17 和 2 号对的接口，对应 `src/llm_client.py`、`src/storage.py`、`src/prompts.py` 和 `docs/prompt_changelog.md`。我这边给的是 `prompts.py` 的模板内容和一份 changelog 草稿，最后合进了 `src/prompts.py` 和 `docs/prompt_changelog.md`。

---

## 一、12.16 的三条接口确认

当时在群里问 2 号：

> 2 号，看了你交付的 llm_client.py 和 storage.py，接口都清楚了，有 3 个点想确认：
>
> 1. storage.py 缺一个"读反馈"的接口。F6 要求"连续两次差评（原因为答非所问）"由 Agent 在下一轮请求里判断，但目前只有 append_feedback，没有读 feedback.csv 的函数。麻烦补一个只读接口，比如 `list_recent_feedback(session_id, limit=2) -> list[dict]`（至少含 rating、reason、created_at），我在 `handle_user_query` 开头调用。
> 2. `src/prompts.py` 的归属。v2.3 第 824 行检查项挂在你名下，你文件头也写了 12.20 前把 rewrite Prompt 迁进去。生成回答和输出核对用的 Prompt（带 `<context>` 隔离、版本号）我这边会写内容——是你建 prompts.py 我把模板文本发你合入，还是直接由我建这个文件？另外 `docs/prompt_changelog.md` 谁负责记录？
> 3. Mock 模式下 `chat()` 固定返回 `citation_ids=[]`。我这边做输出核对时，`answer_with_source` 要求引用来自检索结果，空引用会落到 output_audit_failed，6 号用 `LLM_MOCK=1` 跑流程就全变转人工了。你那边怎么约定的？我倾向 Mock 模式下引用核对放行（用 top3[0] 兜底），你确认一下。

后来定下来的：

- 读反馈接口：2 号在 `storage.py` 补了 `list_recent_feedback`，我在 `tools.py` 里调它判断连续两次差评。
- `prompts.py` 归属：定下来由我写模板内容和 changelog 草稿，发 2 号合入 `src/prompts.py` 和 `docs/prompt_changelog.md`。
- Mock 空引用：我在 `tools.py` 的输出核对里对 `citation_ids=[]` 做了兼容（`LLM_MOCK=1` 时用 `top3[0]` 兜底放行），真实 API 仍严格核对。

---

## 二、12.17 交付模板

交给 2 号的文件：

1. `prompts.py`：我这边用的 6 个 Prompt 常量；
2. `prompt_changelog_4号草稿.md`：两组模板的三轮迭代记录（原稿在 `4给2_prompt_changelog_4号草稿.md`）。

6 个常量与版本：

| 分组 | 常量 | 版本值 |
|---|---|---|
| 生成回答（ANSWER） | `ANSWER_PROMPT_VERSION`、`ANSWER_SYSTEM_PROMPT`、`ANSWER_USER_TEMPLATE` | `answer_v3` |
| 查渠道工具调用（TOOL） | `TOOL_PROMPT_VERSION`、`TOOL_SYSTEM_PROMPT`、`TOOL_USER_TEMPLATE` | `channel_tool_v3` |

当时跟 2 号说的是：

> 我这边 4 号的 tools.py 和 Prompt 模板都写完并自测过了。我发你两个文件：prompts.py 是我用的 6 个模板常量（answer_v3 / channel_tool_v3），请你按之前说的合入 src/prompts.py，常量名和版本号别改，tools.py 直接 `from .prompts import` 引用；prompt_changelog_4号草稿.md 是这两组模板的三轮迭代记录（含改动点、原因、前后输出对比），你合进 docs/prompt_changelog.md 时直接用就行。
> 另外我这边真实 API 测试发现：新进程里第一次调用模型会明显偏慢（实测 5～7 秒，第二次就降到 1～2 秒），按 10 秒总预算偶尔会走到 `error_type=timeout` 降级；功能上没问题（降级返回 transfer_human、ticket=None），但如果演示要稳，可以考虑在应用启动时做一次预热调用，或者接受首次请求偶发转人工。
> 另外等你们把集成分支合并好之后（2 号的 prompts.py、3 号的 rag.py、7 号的 data 都进去后），麻烦说一声，我 pull 下来再跑一遍确认我这边 tools.py 在完整环境里没问题，有联调问题我再在 dev4 改。

为什么盯住这 6 个常量的名字和版本号：

- 变量名不能改：`src/tools.py` 写死了 `from .prompts import ANSWER_PROMPT_VERSION, ANSWER_SYSTEM_PROMPT, ...`，改名会 `ImportError`；
- 模板占位符不能改：`{question}`、`{context}`、`{category_id}`、`{handles_hint}`；
- 两个版本值 `"answer_v3"`、`"channel_tool_v3"` 要和 changelog 里的三轮迭代记录对应。


