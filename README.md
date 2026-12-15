# Bank Copilot

一个使用 FastAPI、DeepSeek 和原生 JavaScript 构建的流式 AI 聊天应用。

## Features

- FastAPI 普通与流式聊天接口
- DeepSeek 流式回答
- Markdown 产品知识库
- 产品名称及别名关键词检索
- 多产品对比检索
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
│   └── products.md       # 教学用产品知识库
├── tests/
│   ├── test_main.py      # 普通与流式路由集成测试
│   └── test_retrieval.py # 检索单元测试
├── main.py              # FastAPI 路由和 HTTP 响应
├── llm.py               # DeepSeek 模型调用
├── retrieval.py         # 产品关键词检索
├── static/
│   ├── index.html       # 页面结构
│   ├── app.js           # 聊天交互和历史记录
│   └── style.css        # 页面样式
├── pyproject.toml
└── README.md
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
