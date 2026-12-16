# Bank Copilot

一个使用 FastAPI、DeepSeek 和原生 JavaScript 构建的流式 AI 聊天应用。

## Features

- FastAPI 普通与流式聊天接口
- DeepSeek 流式回答
- Markdown 与文本型 PDF 知识库，答案附文件、章节和 PDF 页码
- 产品别名匹配、BM25 与向量检索、多文档重排序
- PostgreSQL/pgvector 持久化向量，Redis 缓存检索结果
- 50 题检索评测与 Docker Compose 部署
- 最多 10 条多轮对话历史
- 浏览器 `localStorage` 持久化
- 清空对话
- 桌面和手机响应式布局
- 上游模型错误处理
- pytest 自动化测试

## Run Locally

启动服务：

```bash
uv run uvicorn main:app --reload
```

打开浏览器：

```text
http://127.0.0.1:8000/
```

项目需要在 `.env` 中配置 `DEEPSEEK_API_KEY`。不要提交 `.env` 或公开密钥。

## Project Structure

```text
bank-copilot/
├── knowledge/
│   ├── products.md        # 虚构产品和别名
│   └── operations.md      # 虚构运营手册
├── evaluation/            # 带预期出处和事实的题库
├── static/                # 聊天和工单操作页面
├── tests/                 # Python 和浏览器脚本测试
├── main.py                # FastAPI 请求和流式接口
├── llm.py                 # DeepSeek 调用和工单工具编排
├── retrieval.py           # 检索、历史追问和出处组装
├── knowledge_documents.py # 文档解析与分块
├── knowledge_search.py    # BM25 和向量生成
├── knowledge_storage.py   # pgvector 和 Redis 接入
├── evaluate.py            # 评测入口
└── compose.yaml           # 应用、数据库、缓存三服务
```

## Browser Chat

浏览器使用 `POST /chat/stream` 获取流式回答。

对话历史最多保留 10 条，并存储在浏览器的 `bankCopilotHistory` 中。点击“清空对话”可以删除本地历史。

## Tests

运行全部自动化测试：

```bash
uv run python -m pytest -v
```

测试使用假模型函数验证普通和流式路由，不会调用真实 DeepSeek，也不会消耗 API。

## Curl Test Cases

运行测试前，先启动服务：

```bash
uv run uvicorn main:app --reload
```

## Health Check

```bash
curl -i http://127.0.0.1:8000/health
```

## Chat

使用默认用户名：

```bash
curl -i -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

指定用户名：

```bash
curl -i -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"你好","user_name":"XL"}'
```

测试缺少 `message`，预期返回 `422`：

```bash
curl -i -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{}'
```

测试空白消息，预期返回 `400`：

```bash
curl -i -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"   "}'
```

## Greeting

默认中文：

```bash
curl -i http://127.0.0.1:8000/greet/XL
```

指定英文：

```bash
curl -i "http://127.0.0.1:8000/greet/XL?language=en"
```

## Multi-turn Chat

`history` 用于把之前的对话一起发送给模型，最多包含 10 条消息。每条消息的 `role` 只能是 `user` 或 `assistant`。

```bash
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"我最喜欢的数字是什么？","user_name":"Joe","history":[{"role":"user","content":"我最喜欢的数字是17"},{"role":"assistant","content":"好的，我记住了"}]}'
```

## Streaming Chat

`POST /chat/stream` 会在 DeepSeek 生成内容时逐行返回 JSON（NDJSON），正常内容的 `type` 为 `answer`。`curl -N` 会关闭客户端缓冲，让每条消息到达后立即显示。

客户端可用 `POST /chat/stream?progress=true` 订阅查询进度。模型请求查询工单时，服务端会在执行工具前发送 `{"type":"progress","stage":"querying_tickets"}`。进度消息用于界面提示，不计入回答正文。

```bash
curl -N -i -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message":"用一句话解释生成器","user_name":"Joe"}'
```

流式接口同样支持最多 10 条历史消息：

```bash
curl -N -i -X POST http://127.0.0.1:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message":"我最喜欢的数字是什么？","user_name":"Joe","history":[{"role":"user","content":"我最喜欢的数字是17"},{"role":"assistant","content":"好的，我记住了"}]}'
```

空白消息会在流开始前返回 `400`。如果模型服务在流开始后失败，HTTP 状态码已经发送，接口会发送 `type` 为 `error` 的消息；浏览器显示提示，并且不保存这一轮对话。

网页可在回复过程中点击「停止生成」。浏览器会中止请求，保留已显示的文字，本轮对话不会加入历史。

## Day 17 请求追踪

服务端为每次 HTTP 请求生成一个 UUID，并在响应头 `X-Request-ID` 中返回。聊天请求失败时，网页会在错误提示中附上已收到的请求编号。可以用该编号在服务端日志中查找对应的路由、模型错误或工单查询错误。

```bash
curl -i http://127.0.0.1:8000/health
```

`/chat/stream` 可能已经发送 HTTP `200`，之后才出现模型错误。这时响应流会发出 `error` 事件，服务端会用原请求编号记录 `chat_stream_failed`。请求追踪日志记录路由模板、错误类型和工具名等排查字段，省略聊天正文、访问令牌和上游错误正文。

## Day 18 请求耗时和结果

请求结束时，服务端日志会记录 `status`、`outcome` 和 `duration_ms`。耗时从请求进入应用开始，到服务端处理结束为止，包含流式生成过程。

```text
request_id=… method=POST route=/chat/stream status=200 outcome=error duration_ms=1542.8
```

用 `outcome` 判断流式聊天的结果。`success` 表示服务端生成并发送完回复，`error` 表示请求或生成报错，`interrupted` 表示响应未完整发出，例如客户端在生成中断开连接。

## Day 19 首段回答耗时

`first_answer_ms` 记录从请求进入应用到服务端准备发送第一段 `answer` 正文的毫秒数。`progress` 事件可以先提示用户正在查询工单。未生成正文时，例如查询进度后直接报错，这个字段显示 `-`。如果已经生成正文，后续报错时也会保留首段耗时。

```text
request_id=… method=POST route=/chat/stream status=200 outcome=success duration_ms=2500.0 first_answer_ms=750.0
```

用 `X-Request-ID` 查找这条日志，可以同时查看首段等待时间和服务端总耗时。浏览器收到并显示正文的时间还受网络传输和页面渲染影响。

## Day 20 知识库出处

以「星河成长账户最低多少钱起存？」为例，服务端检索到产品段落后，将正文交给模型，同时从 Markdown 文件路径和标题生成出处。产品别名命中同一段时只列一次，对比多个产品时会列出命中的多个段落。追问沿用历史里匹配到的产品资料。

- `POST /chat` 在回答 JSON 中返回 `sources`。
- `POST /chat/stream` 在成功完成时将 `sources` 放在最后一条 `done` 消息中。
- 未检索到产品资料时响应省略 `sources`。流式回答报错时只发送错误提示，网页不会将这一轮保存到历史。

```json
{"type":"done","sources":[{"file":"knowledge/products.md","section":"星河成长账户"}]}
```

网页在回答下方显示参考资料。普通聊天刷新后会恢复已保存的出处。带工单令牌的聊天只在当前页面内存中保存。出处代表本轮提供给模型的资料，可用文件名和章节核对回答里的具体事实。

## 多文档检索

把 UTF-8 Markdown 或文本型 PDF 放进 `knowledge/` 或 `BANK_COPILOT_KNOWLEDGE_DIR` 指定的知识目录。Markdown 按标题分节，PDF 按页提取文字，再对长段落分块。PDF 出处含从 1 开始的页码。扫描件需要先做 OCR。演示知识库使用虚构资料。

- `products.md` 或 `products/` 下的 Markdown 用二级标题定义产品，写成 `正式名称 | 别名`。精确命中优先保留所有匹配产品的资料。
- 其他 Markdown 和 PDF 走 BM25 与向量检索，再按关键词覆盖与标题匹配重排序。遇到「那……」一类追问时，检索会尝试拼上最近的用户问题。
- 两个聊天接口都可传 `knowledge_kind`，使用 `product` 或 `reference` 缩小范围。
- 默认 `hash` 用词项哈希生成本地向量，适合离线练习。配置 `BANK_COPILOT_EMBEDDINGS=openai` 和 `BANK_COPILOT_EMBEDDING_API_KEY` 可启用语义向量。此模式会把文档片段和检索查询发送给 OpenAI。
- PostgreSQL 按知识库内容和向量模型版本存储向量。Redis 用查询摘要和版本作为键，缓存命中的片段编号 10 分钟。未配置时走本地检索。Redis 连接失败时直接检索，pgvector 连接失败时在应用内计算向量相似度。

```mermaid
flowchart TD
    D[Markdown 与 PDF] --> C[章节与分页分块]
    C --> S[检索索引]
    Q[用户问题与上下文] --> R[别名匹配与混合检索]
    S --> R
    P[pgvector] <--> R
    K[Redis] <--> R
    R --> L[DeepSeek 生成回答]
    R --> A[文件与章节出处]
    L --> B[FastAPI 聊天响应]
    A --> B
```

## 评测与部署

```bash
uv run --locked python -m pytest -q
node --test tests/test_app.js tests/test_ticket_close.js
uv run --locked python -m evaluate
```

题库覆盖产品别名、多产品对比、手册检索、多轮追问、无资料以及工单问题。默认离线检查预期出处、首条命中和上下文事实。用 `--live` 可以额外向 DeepSeek 提问并检查生成答案是否包含预期事实。用 `--dataset` 可以指定单独的评测集。

本机演示可以用 Compose 启动完整栈。首次运行时从 `.env.example` 创建 `.env` 并填入 DeepSeek 密钥。已有 `.env` 时继续使用现有配置。

```bash
docker compose up --build --wait
docker compose exec app python -m evaluate
docker compose down
```

应用在 `http://127.0.0.1:8000`，PostgreSQL 和 Redis 仅在 Compose 网络内访问。工单 SQLite 和 PostgreSQL 分别使用持久卷。本机直接运行继续使用项目目录里的工单数据库。容器演示使用独立的工单数据库。

诊断时用 `docker compose logs app` 查看请求编号、耗时、流式结果及知识库降级日志。容器健康检查通过 `/health` 验证 Web 进程启动。完整栈还可用 `docker compose exec app python -m evaluate` 检查实际检索。

## 关单记录

Day 16 使用服务端配置的员工访问令牌演示身份认证和工单级权限。生成两枚临时演示令牌，并将输出的一行追加到本地 `.env`：

```bash
uv run python - <<'PY'
import json
from secrets import token_urlsafe

grants = {
    "u_42": {"token": token_urlsafe(32), "close": ["T-1025"], "read": ["T-1024"]},
    "u_87": {"token": token_urlsafe(32), "read": ["T-1025"]},
}
print("BANK_COPILOT_TICKET_GRANTS=" + json.dumps(grants))
PY
```

重启服务，展开首页的「工单管理」，填入对应员工的令牌。上面的 `u_42` 可以预览并确认关闭 `T-1025`，`u_87` 可以查询同一张工单及其关单记录。配置中的 `close` 也包含对应工单的查看权限。未配置的员工没有工单访问权限。

网页和 API 都使用 `Authorization: Bearer <token>`。普通聊天可以匿名使用，聊天中的工单工具会检查当前员工的查看权限。授权查询的工单结果会发送给 DeepSeek 生成回答，持令牌发起的网页聊天只保存在当前页面内存中。令牌属于本地教学配置，真实员工登录由部署环境的身份服务提供。

关单预览会保存员工 ID。确认和重试时，服务端会重新验证员工的关单权限，并核对确认凭证的归属。关单成功时，SQLite 在同一事务里更新状态、保存确认结果，并记录 UTC 关闭时间与操作者。预览者可用原确认凭证重试已成功的操作。

`GET /tickets/{ticket_id}/close-audit` 返回关单记录，其中 `operator_id` 是确认关单的员工 ID。已有工单暂无记录时返回 `[]`，在可查看范围内的工单不存在时返回 `404`。旧记录保留原关闭时间，操作者字段显示「未登记」。升级前创建的确认凭证需要重新预览。填入有权限的访问令牌后，也可以在聊天中问「谁关闭了 T-1025？」。
