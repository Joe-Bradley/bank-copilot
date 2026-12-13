from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletionMessage

import llm


def test_ask_deepseek_uses_non_streaming_request(monkeypatch):
    captured = {}

    def fake_create(*, model, messages, stream, tools):
        captured["model"] = model
        captured["messages"] = messages
        captured["stream"] = stream
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="模拟回答", tool_calls=None),
                    finish_reason="stop",
                )
            ]
        )

    monkeypatch.setattr(
        llm.client.chat.completions,
        "create",
        fake_create,
    )

    answer = llm.ask_deepseek("你好")

    assert answer == "模拟回答"
    assert captured["model"] == "deepseek-flash"
    assert captured["stream"] is False
    assert captured["messages"][-1] == {
        "role": "user",
        "content": "你好",
    }


@pytest.mark.parametrize("stream", [False, True])
def test_chat_sends_ticket_results_back_to_model(monkeypatch, stream):
    tool_calls = [
        {
            "id": call_id,
            "type": "function",
            "function": {
                "name": "lookup_ticket",
                "arguments": f'{{"ticket_id": "{ticket_id}"}}',
            },
        }
        for call_id, ticket_id in [("call_1", "T-1024"), ("call_2", "T-9999")]
    ]
    tool_request = ChatCompletionMessage.model_validate({
        "role": "assistant",
        "tool_calls": tool_calls,
    })
    requests = []

    def fake_create(**request):
        requests.append({**request, "messages": list(request["messages"])})
        if request["stream"]:
            return [
                SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content=content),
                    finish_reason=finish_reason,
                )])
                for content, finish_reason in [
                    ("T-1024 正在处理中，", None),
                    ("", None),
                    ("未找到 T-9999。", None),
                    (None, "stop"),
                ]
            ]
        reply = tool_request if len(requests) == 1 else SimpleNamespace(
            content="T-1024 正在处理中，未找到 T-9999。"
        )
        return SimpleNamespace(choices=[SimpleNamespace(
            message=reply,
            finish_reason="tool_calls" if reply is tool_request else "stop",
        )])

    monkeypatch.setattr(llm.client.chat.completions, "create", fake_create)

    question = "查一下 T-1024 和 T-9999"
    if stream:
        assert list(llm.stream_deepseek(question)) == [
            "T-1024 正在处理中，", "未找到 T-9999。"
        ]
    else:
        assert llm.ask_deepseek(question) == "T-1024 正在处理中，未找到 T-9999。"
    first, second = requests
    assert first["stream"] is False
    assert second["stream"] is stream
    assert first["tools"] == [llm.ticket_tool]
    assert second["messages"] == first["messages"] + [
        {"role": "assistant", "tool_calls": tool_calls},
        {"role": "tool", "tool_call_id": "call_1", "content": '{"status": "处理中"}'},
        {"role": "tool", "tool_call_id": "call_2", "content": '{"error": "未找到该工单"}'},
    ]


@pytest.mark.parametrize("finish_reason", ["length", None])
def test_stream_deepseek_rejects_incomplete_stream(monkeypatch, finish_reason):
    monkeypatch.setattr(llm, "_prepare_tool_response", lambda messages: None)
    chunks = [
        SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content=content),
            finish_reason=reason,
        )])
        for content, reason in [("部分回复", None), (None, finish_reason)]
    ]
    monkeypatch.setattr(llm.client.chat.completions, "create", lambda **kwargs: chunks)

    reply = llm.stream_deepseek("查工单")
    assert next(reply) == "部分回复"
    with pytest.raises(llm.IncompleteResponseError):
        next(reply)


@pytest.mark.parametrize("finish_reason", ["stop", "length", None])
def test_stream_deepseek_yields_direct_answer(monkeypatch, finish_reason):
    captured = {}

    def fake_create(*, model, messages, stream, tools):
        captured["stream"] = stream
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="你好！", tool_calls=None),
            finish_reason=finish_reason,
        )])

    monkeypatch.setattr(
        llm.client.chat.completions,
        "create",
        fake_create,
    )

    reply = llm.stream_deepseek("你好")
    assert next(reply) == "你好！"
    assert captured["stream"] is False
    if finish_reason == "stop":
        assert list(reply) == []
    else:
        with pytest.raises(llm.IncompleteResponseError):
            next(reply)
