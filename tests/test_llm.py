import json
from sqlite3 import OperationalError
from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletionMessage

import llm
import ticket_tools
from ticket_auth import TicketOperator


OPERATOR = TicketOperator(employee_id="u_42", read={"T-1024", "T-9999"}, close={"T-1025"})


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


@pytest.mark.parametrize("stream, include_progress", [(False, False), (True, False), (True, True)])
def test_chat_sends_ticket_results_back_to_model(tmp_path, monkeypatch, stream, include_progress):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")
    monkeypatch.setattr(ticket_tools, "time", lambda: 1000)
    confirmation = ticket_tools.prepare_ticket_close("T-1025", OPERATOR)
    ticket_tools.close_ticket(confirmation["confirmation_id"], OPERATOR)

    tool_calls = [
        {
            "id": call_id,
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": json.dumps({"ticket_id": ticket_id}),
            },
        }
        for call_id, tool_name, ticket_id in [
            ("call_1", "lookup_ticket", "T-1024"),
            ("call_2", "lookup_ticket", "T-9999"),
            ("call_3", "list_ticket_close_audit", " t-1025 "),
            ("call_4", "list_ticket_close_audit", "T-1024"),
            ("call_5", "list_ticket_close_audit", "T-9999"),
            ("call_6", "list_ticket_close_audit", "invalid"),
        ]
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
                    ("T-1025 有关单记录。", None),
                    (None, "stop"),
                ]
            ]
        reply = tool_request if len(requests) == 1 else SimpleNamespace(
            content="T-1024 正在处理中，T-1025 有关单记录。"
        )
        return SimpleNamespace(choices=[SimpleNamespace(
            message=reply,
            finish_reason="tool_calls" if reply is tool_request else "stop",
        )])

    monkeypatch.setattr(llm.client.chat.completions, "create", fake_create)

    question = "查一下 T-1024 的状态和 T-1025 的关单记录"
    if stream:
        reply_stream = llm.stream_deepseek(question, include_progress=include_progress, operator=OPERATOR)
        if include_progress:
            assert next(reply_stream) is llm.ChatProgress.QUERYING_TICKETS
            assert len(requests) == 1
        assert list(reply_stream) == [
            "T-1024 正在处理中，", "T-1025 有关单记录。"
        ]
    else:
        assert llm.ask_deepseek(question, operator=OPERATOR) == "T-1024 正在处理中，T-1025 有关单记录。"
    first, second = requests
    assert first["stream"] is False
    assert second["stream"] is stream
    assert first["tools"] == [llm.ticket_tool, llm.ticket_close_audit_tool]
    assert "tools" not in second
    prefix_length = len(first["messages"]) + 1
    assert second["messages"][:prefix_length] == first["messages"] + [
        {"role": "assistant", "tool_calls": tool_calls}
    ]
    tool_messages = second["messages"][prefix_length:]
    assert [(message["role"], message["tool_call_id"]) for message in tool_messages] == [
        ("tool", call["id"]) for call in tool_calls
    ]
    assert [json.loads(message["content"]) for message in tool_messages] == [
        {"status": "处理中"},
        {"error": "未找到该工单"},
        [{
            "ticket_id": "T-1025",
            "previous_status": "已完成",
            "new_status": "已关闭",
            "closed_at": "1970-01-01T00:16:40+00:00",
            "operator_id": "u_42",
        }],
        [],
        {"error": "未找到该工单"},
        {"error": "请输入类似 T-1024 的工单编号"},
    ]


def test_ticket_tool_failures_keep_successful_results(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(ticket_tools, "TICKET_DB_PATH", tmp_path / "tickets.sqlite3")

    def fail_audit(ticket_id, operator):
        raise OperationalError("simulated SQLite failure")

    monkeypatch.setitem(llm.TICKET_TOOL_HANDLERS, "list_ticket_close_audit", (
        llm.ticket_close_audit_tool, fail_audit,
    ))
    valid_arguments = '{"ticket_id":"T-1025"}'
    tool_calls = [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
        for call_id, name, arguments in [
            ("audit", "list_ticket_close_audit", valid_arguments),
            ("unavailable", "close_ticket", valid_arguments),
            ("malformed", "lookup_ticket", '{"ticket_id":'),
            ("status", "lookup_ticket", valid_arguments),
        ]
    ]
    tool_request = ChatCompletionMessage.model_validate({
        "role": "assistant", "tool_calls": tool_calls,
    })

    def fake_create(*, messages, **request):
        if "tools" in request:
            message, finish_reason = tool_request, "tool_calls"
        else:
            tool_results = {
                item["tool_call_id"]: json.loads(item["content"])
                for item in messages if item["role"] == "tool"
            }
            assert tool_results == {
                "audit": {"error": "工单数据暂时无法查询，请稍后重试"},
                "unavailable": {"error": "该工单工具不可用"},
                "malformed": {"error": "工单查询参数不是有效的 JSON"},
                "status": {"status": "已完成"},
            }
            message = SimpleNamespace(content="T-1025 已完成，关单记录暂时无法查询。")
            finish_reason = "stop"
        return SimpleNamespace(choices=[SimpleNamespace(
            message=message, finish_reason=finish_reason,
        )])

    monkeypatch.setattr(llm.client.chat.completions, "create", fake_create)
    assert llm.ask_deepseek("T-1025 状态是什么？什么时候关闭的？", operator=OPERATOR) == (
        "T-1025 已完成，关单记录暂时无法查询。"
    )
    assert "ticket_query_failed tool=list_ticket_close_audit error=OperationalError" in caplog.text


@pytest.mark.parametrize("finish_reason", ["length", None])
def test_stream_deepseek_rejects_incomplete_stream(monkeypatch, finish_reason):
    tool_request = SimpleNamespace(message=SimpleNamespace(tool_calls=[object()]))
    monkeypatch.setattr(llm, "_request_ticket_reply", lambda messages: tool_request)
    monkeypatch.setattr(llm, "_append_tool_results", lambda messages, reply, operator: None)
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
