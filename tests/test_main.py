import asyncio
import json
from sqlite3 import OperationalError
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import httpx2
import pytest
from fastapi.testclient import TestClient
from openai import APIError
from openai.types.chat import ChatCompletionMessage
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse

import llm
import main
import request_trace
import ticket_tools

client = TestClient(main.app)


def test_request_ids_are_generated_per_request(caplog):
    caplog.set_level("INFO", logger=main.logger.name)
    response = client.get("/health", headers={"X-Request-ID": "client-supplied"})
    invalid = client.post("/chat", json={})

    assert response.status_code == 200
    assert invalid.status_code == 422
    first = response.headers["X-Request-ID"]
    second = invalid.headers["X-Request-ID"]
    assert UUID(first).version == UUID(second).version == 4
    assert first != second
    assert any(line.startswith(f"request_id={first} method=GET route=/health status=200 outcome=success duration_ms=")
               for line in caplog.messages)
    assert any(line.startswith(f"request_id={second} method=POST route=/chat status=422 outcome=error duration_ms=")
               for line in caplog.messages)


def test_stream_summary_records_duration_after_generation(monkeypatch, caplog):
    caplog.set_level("INFO", logger=main.logger.name)
    now = 10.0
    monkeypatch.setattr(request_trace, "perf_counter", lambda: now)

    def fake_stream(*args, **kwargs):
        nonlocal now
        now = 10.25
        yield main.ChatProgress.QUERYING_TICKETS
        now = 10.75
        yield "第一段"
        assert not any("duration_ms=" in line for line in caplog.messages)
        now = 11.5
        yield "第二段"
        now = 12.5

    monkeypatch.setattr(main, "stream_deepseek", fake_stream)
    response = client.post("/chat/stream", json={"message": "你好"})

    assert response.status_code == 200
    assert json.loads(response.text.splitlines()[-1]) == {"type": "done"}
    request_id = response.headers["X-Request-ID"]
    assert (
        f"request_id={request_id} method=POST route=/chat/stream status=200 "
        "outcome=success duration_ms=2500.0 first_answer_ms=750.0"
    ) in caplog.messages


def test_stream_summary_tracks_disconnect_before_body_completes(caplog):
    caplog.set_level("INFO", logger=main.logger.name)
    scope = {"type": "http", "method": "POST", "asgi": {"spec_version": "2.4"}}

    async def stream():
        yield b"first chunk"
        yield b"second chunk"

    async def receive():
        return {"type": "http.disconnect"}

    sent = []

    async def send(message):
        if len(sent) == 2:
            raise OSError("client disconnected")
        sent.append(message)

    response = request_trace.RequestTraceMiddleware(StreamingResponse(stream()))
    with pytest.raises(ClientDisconnect):
        asyncio.run(response(scope, receive, send))

    assert sent[1]["body"] == b"first chunk"
    assert any("status=200 outcome=interrupted" in line for line in caplog.messages)


def test_chat_failure_logs_request_id_without_provider_error_text(monkeypatch, caplog):
    api_error = APIError(
        "private provider response", request=httpx2.Request("POST", "https://example.com"), body=None,
    )
    monkeypatch.setattr(main, "ask_deepseek", Mock(side_effect=api_error))
    response = client.post("/chat", json={"message": "你好"})

    assert response.status_code == 502
    request_id = response.headers["X-Request-ID"]
    assert f"request_id={request_id} chat_failed error=APIError" in caplog.messages
    assert "private provider response" not in caplog.text


def test_unexpected_chat_failure_returns_request_id(monkeypatch, caplog):
    monkeypatch.setattr(main, "ask_deepseek", Mock(side_effect=RuntimeError("private details")))
    response = TestClient(main.app, raise_server_exceptions=False).post(
        "/chat", json={"message": "你好"},
    )

    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert response.headers["Cache-Control"] == "no-store"
    request_id = response.headers["X-Request-ID"]
    assert f"request_id={request_id} request_failed error=RuntimeError" in caplog.messages
    assert "private details" not in caplog.text


@pytest.mark.parametrize("has_answer", [False, True])
def test_unexpected_stream_failure_sends_error_and_logs_first_answer(monkeypatch, caplog, has_answer):
    caplog.set_level("INFO", logger=main.logger.name)
    now = 10.0
    monkeypatch.setattr(request_trace, "perf_counter", lambda: now)

    def broken_stream(*args, **kwargs):
        nonlocal now
        now = 10.1
        yield main.ChatProgress.QUERYING_TICKETS
        if has_answer:
            now = 10.5
            yield "第一段"
            now = 10.8
            yield "第二段"
        now = 11.2
        raise RuntimeError("private details")

    monkeypatch.setattr(main, "stream_deepseek", broken_stream)
    response = client.post("/chat/stream", json={"message": "星河成长账户最低多少钱起存？"})

    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [event["type"] for event in events] == (
        ["progress", "answer", "answer", "error"] if has_answer else ["progress", "error"]
    )
    assert [event["content"] for event in events if event["type"] == "answer"] == (
        ["第一段", "第二段"] if has_answer else []
    )
    assert events[-1] == {"type": "error", "message": "回复中断，请稍后重试"}
    request_id = response.headers["X-Request-ID"]
    assert f"request_id={request_id} chat_stream_failed error=RuntimeError" in caplog.messages
    first_answer_ms = "500.0" if has_answer else "-"
    assert (
        f"request_id={request_id} method=POST route=/chat/stream status=200 "
        f"outcome=error duration_ms=1200.0 first_answer_ms={first_answer_ms}"
    ) in caplog.messages
    assert "private details" not in caplog.text


def test_stream_tool_failure_uses_same_request_id(monkeypatch, caplog, ticket_headers):
    schema, _ = llm.TICKET_TOOL_HANDLERS["lookup_ticket"]
    monkeypatch.setitem(llm.TICKET_TOOL_HANDLERS, "lookup_ticket", (
        schema, Mock(side_effect=OperationalError("private database details")),
    ))
    tool_request = ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [{
            "id": "lookup",
            "type": "function",
            "function": {"name": "lookup_ticket", "arguments": '{"ticket_id":"T-1025"}'},
        }],
    })
    monkeypatch.setattr(llm.client.chat.completions, "create", Mock(side_effect=[
        SimpleNamespace(choices=[SimpleNamespace(message=tool_request, finish_reason="tool_calls")]),
        [SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content="暂时无法查询"), finish_reason="stop",
        )])],
    ]))

    response = client.post(
        "/chat/stream", json={"message": "查工单"}, headers=ticket_headers["u_42"],
    )
    assert response.status_code == 200
    request_id = response.headers["X-Request-ID"]
    assert f"request_id={request_id} ticket_query_failed tool=lookup_ticket error=OperationalError" in caplog.messages
    assert "private database details" not in caplog.text


def test_chat_stream_reads_audit_created_by_close_api(tmp_path, monkeypatch, ticket_headers):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    monkeypatch.setattr(ticket_tools, "time", lambda: 1000)
    client = TestClient(main.app, headers=ticket_headers["u_42"])
    ticket_id = "T-1025"
    preview = client.post("/tickets/close/preview", json={"ticket_id": ticket_id})
    assert preview.status_code == 200
    confirmed = client.post("/tickets/close/confirm", json={
        "confirmation_id": preview.json()["confirmation_id"],
    })
    assert confirmed.status_code == 200

    audit = client.get(f"/tickets/{ticket_id}/close-audit")
    assert audit.status_code == 200
    assert audit.json() == [{
        "ticket_id": ticket_id, "previous_status": "已完成", "new_status": "已关闭",
        "closed_at": "1970-01-01T00:16:40+00:00", "operator_id": "u_42",
    }]
    tool_request = ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": [{
            "id": "audit",
            "type": "function",
            "function": {
                "name": "list_ticket_close_audit",
                "arguments": json.dumps({"ticket_id": ticket_id}),
            },
        }],
    })
    answer = "T-1025 的关闭时间为 1970-01-01 00:16:40 UTC。"
    expected_tool_result = audit.json()

    def fake_create(*, messages, stream, **kwargs):
        if not stream:
            return SimpleNamespace(choices=[SimpleNamespace(
                message=tool_request, finish_reason="tool_calls",
            )])
        assert messages[-1]["tool_call_id"] == "audit"
        assert json.loads(messages[-1]["content"]) == expected_tool_result
        return [SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content=answer), finish_reason="stop",
        )])]

    monkeypatch.setattr(llm.client.chat.completions, "create", fake_create)
    response = client.post("/chat/stream?progress=true", json={
        "message": f"{ticket_id} 什么时候关闭的？",
    })
    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "progress", "stage": "querying_tickets"},
        {"type": "answer", "content": answer},
        {"type": "done"},
    ]

    expected_tool_result = {"error": "没有权限查看该工单"}
    response = TestClient(main.app, headers=ticket_headers["other_desk"]).post(
        "/chat/stream", json={"message": f"谁关闭了 {ticket_id}？", "user_name": "u_42"},
    )
    assert response.status_code == 200
    assert json.loads(response.text.splitlines()[-1]) == {"type": "done"}


@pytest.mark.parametrize("use_tool", [False, True], ids=["direct", "after-tool"])
@pytest.mark.parametrize("finish_reason, status_code", [("stop", 200), ("length", 502)])
def test_chat_checks_final_answer_finish_reason(monkeypatch, use_tool, finish_reason, status_code):
    content = "T-1024 正在处理中"
    final_reply = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=None),
        finish_reason=finish_reason,
    )])
    replies = [final_reply]
    if use_tool:
        tool_reply = ChatCompletionMessage.model_validate({
            "role": "assistant",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "lookup_ticket",
                    "arguments": '{"ticket_id":"T-1024"}',
                },
            }],
        })
        replies.insert(0, SimpleNamespace(choices=[SimpleNamespace(
            message=tool_reply, finish_reason="tool_calls",
        )]))

    create = Mock(side_effect=replies)
    monkeypatch.setattr(llm.client.chat.completions, "create", create)

    response = client.post("/chat", json={"message": "查一下 T-1024", "user_name": "Joe"})

    assert create.call_count == (2 if use_tool else 1)
    assert response.status_code == status_code
    if status_code == 200:
        assert response.json() == {"answer": f"Joe，{content}"}
    else:
        assert response.json() == {"detail": "回复达到长度上限，请缩短问题后重试"}


def test_chat_passes_retrieved_context_to_llm(
    monkeypatch,
):
    captured = {}

    def fake_ask_deepseek(
        message,
        history,
        context,
        *,
        operator,
    ):
        captured["message"] = message
        captured["history"] = history
        captured["context"] = context
        return "测试回答"

    monkeypatch.setattr(
        main,
        "ask_deepseek",
        fake_ask_deepseek,
    )

    response = client.post(
        "/chat",
        json={
            "message": (
                "比较星河成长账户和"
                "稳享养老存款的最低起存金额"
            ),
            "user_name": "Joe",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "answer": "Joe，测试回答",
        "sources": [
            {"file": "knowledge/products.md", "section": "星河成长账户"},
            {"file": "knowledge/products.md", "section": "稳享养老存款"},
        ],
    }

    assert captured["history"] == []
    assert "星河成长账户" in captured["context"]
    assert "100元" in captured["context"]
    assert "稳享养老存款" in captured["context"]
    assert "10,000元" in captured["context"]


def test_chat_stream_passes_context_to_llm(
    monkeypatch,
):
    captured = {}

    def fake_stream_deepseek(
        message,
        history,
        context,
        *,
        include_progress,
        operator,
    ):
        assert include_progress is False
        captured["history"] = history
        captured["context"] = context

        yield "第一段"
        yield "第二段"

    monkeypatch.setattr(
        main,
        "stream_deepseek",
        fake_stream_deepseek,
    )

    response = client.post(
        "/chat/stream",
        json={
            "message": (
                "比较星河成长账户和"
                "稳享养老存款的最低起存金额"
            ),
        },
    )

    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "answer", "content": "第一段"},
        {"type": "answer", "content": "第二段"},
        {"type": "done", "sources": [
            {"file": "knowledge/products.md", "section": "星河成长账户"},
            {"file": "knowledge/products.md", "section": "稳享养老存款"},
        ]},
    ]
    assert response.headers[
        "content-type"
    ].startswith("application/x-ndjson")

    assert captured["history"] == []
    assert "星河成长账户" in captured["context"]
    assert "100元" in captured["context"]
    assert "稳享养老存款" in captured["context"]
    assert "10,000元" in captured["context"]


def test_chat_follow_up_passes_history_context_to_llm(
    monkeypatch,
):
    captured = {}

    def fake_ask_deepseek(
        message,
        history,
        context,
        *,
        operator,
    ):
        captured["history"] = history
        captured["context"] = context
        return "可以通过手机银行或营业网点办理。"

    monkeypatch.setattr(
        main,
        "ask_deepseek",
        fake_ask_deepseek,
    )

    response = client.post(
        "/chat",
        json={
            "message": "那在哪里办理？",
            "history": [
                {
                    "role": "user",
                    "content": "星河成长账户最低起存金额是多少？",
                },
                {
                    "role": "assistant",
                    "content": "最低起存金额是100元。",
                },
            ],
        },
    )

    assert response.status_code == 200
    assert captured["context"] is not None
    assert "星河成长账户" in captured["context"]
    assert "办理渠道：手机银行、营业网点" in captured["context"]


def test_chat_stream_follow_up_uses_history_context(monkeypatch):
    captured = {}

    def fake_stream_deepseek(message, history, context, *, include_progress, operator):
        captured["history"] = history
        captured["context"] = context
        yield "测试回答"

    # monkeypatch是pytest提供的一个fixture，用于在测试中临时修改对象的属性或方法
    monkeypatch.setattr(main, "stream_deepseek", fake_stream_deepseek)

    response = client.post(
        "/chat/stream",
        json={
            "message": "那在哪里办理？",
            "history": [
                {
                    "role": "user",
                    "content": "星河成长账户最低起存金额是多少？",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "answer", "content": "测试回答"},
        {"type": "done", "sources": [
            {"file": "knowledge/products.md", "section": "星河成长账户"},
        ]},
    ]
    assert captured["history"][0]["role"] == "user"
    assert captured["context"] is not None
    assert "星河成长账户" in captured["context"]


def test_chat_stream_reports_error_after_query_progress(monkeypatch):
    def fake_stream_deepseek(message, history, context, *, include_progress, operator):
        assert include_progress is True
        yield main.ChatProgress.QUERYING_TICKETS
        raise APIError(
            "test error",
            request=httpx2.Request("POST", "https://example.com"),
            body=None,
        )

    monkeypatch.setattr(main, "stream_deepseek", fake_stream_deepseek)
    response = client.post("/chat/stream?progress=true", json={"message": "查一下 T-1025"})

    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "progress", "stage": "querying_tickets"},
        {"type": "error", "message": "大模型服务暂时不可用"},
    ]


from llm import build_messages


def test_build_messages_keeps_context_history_and_question():
    history = [
        {"role": "user", "content": "星河成长账户是什么？"},
        {"role": "assistant", "content": "这是一个成长账户。"},
    ]
    context = "## 星河成长账户\n办理渠道：手机银行、营业网点"

    messages = build_messages(
        "那在哪里办理？",
        history=history,
        context=context,
    )

    assert "办理渠道：手机银行、营业网点" in messages[0]["content"]
    assert messages[1:3] == history
    assert messages[-1] == {"role": "user", "content": "那在哪里办理？"}

def test_build_messages_without_context():
    messages = build_messages("月亮账户怎么开户？")

    assert len(messages) == 2
    assert messages[0]["role"] == "system"
    assert "没有检索到匹配的产品资料" in messages[0]["content"]
    assert messages[1] == {
        "role": "user",
        "content": "月亮账户怎么开户？",
    }

def test_chat_stream_rejects_too_many_history_messages(monkeypatch):
    def fake_stream_deepseek(*args, **kwargs):
        raise AssertionError("不应调用模型")

    monkeypatch.setattr(main, "stream_deepseek", fake_stream_deepseek)

    response = client.post(
        "/chat/stream",
        json={
            "message": "你好",
            "history": [
                {"role": "user", "content": f"第{i}条"}
                for i in range(11)
            ],
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "history"]

def test_chat_stream_rejects_system_role_in_history():
    response = client.post(
        "/chat/stream",
        json={
            "message": "你好",
            "history": [
                {"role": "system", "content": "上一条消息"}
            ],
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == [
        "body", "history", 0, "role"
    ]


def test_chat_stream_reports_error_after_partial_answer(monkeypatch, caplog):
    # 1. 模拟模型先返回一段回答，然后发生错误
    def fake_stream_deepseek(message, history, context, *, include_progress, operator):
        yield "你好"
        raise APIError(
            "test error",
            request=httpx2.Request("POST", "https://example.com"),
            body=None,
        )

    # 2. 临时替换 main.py 使用的模型函数
    monkeypatch.setattr(
        main,
        "stream_deepseek",
        fake_stream_deepseek,
    )

    # 3. 向流式接口发送测试请求
    response = client.post(
        "/chat/stream",
        json={"message": "你好"},
    )

    # 4. 检查 HTTP 状态码
    assert response.status_code == 200
    request_id = response.headers["X-Request-ID"]
    assert f"request_id={request_id} chat_stream_failed error=APIError" in caplog.messages

    # 5. 把响应按行拆开，每一行解析成 Python 字典
    #    再检查回答消息和错误消息的内容及顺序
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "answer", "content": "你好"},
        {"type": "error", "message": "大模型服务暂时不可用"},
    ]
