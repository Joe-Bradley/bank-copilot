import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx2
import pytest
from fastapi.testclient import TestClient
from openai import APIError
from openai.types.chat import ChatCompletionMessage

import llm
import main

client = TestClient(main.app)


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
        "answer": "Joe，测试回答"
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
    ):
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
        {"type": "done"},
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

    def fake_stream_deepseek(message, history, context):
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
        {"type": "done"},
    ]
    assert captured["history"][0]["role"] == "user"
    assert captured["context"] is not None
    assert "星河成长账户" in captured["context"]


def test_chat_stream_reports_error_after_partial_answer(monkeypatch):
    def fake_stream_deepseek(message, history, context):
        yield "你好"
        raise APIError(
            "test error",
            request=httpx2.Request("POST", "https://example.com"),
            body=None,
        )

    monkeypatch.setattr(main, "stream_deepseek", fake_stream_deepseek)
    response = client.post("/chat/stream", json={"message": "你好"})

    assert response.status_code == 200
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "answer", "content": "你好"},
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
    def fake_stream_deepseek(*args):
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


def test_chat_stream_reports_error_after_partial_answer(monkeypatch):
    # 1. 模拟模型先返回一段回答，然后发生错误
    def fake_stream_deepseek(message, history, context):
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

    # 5. 把响应按行拆开，每一行解析成 Python 字典
    #    再检查回答消息和错误消息的内容及顺序
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {"type": "answer", "content": "你好"},
        {"type": "error", "message": "大模型服务暂时不可用"},
    ]
