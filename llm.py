import json
import os
import re

from dotenv import load_dotenv
from openai import OpenAI

from ticket_tools import lookup_ticket, ticket_tool

load_dotenv()

api_key = os.getenv("DEEPSEEK_API_KEY")

if not api_key:
    raise RuntimeError("DEEPSEEK_API_KEY is not configured")

client = OpenAI(
    api_key=api_key,
    base_url="https://api.deepseek.com",
    timeout=15.0,
    max_retries=1,
)


#输出的是messages列表，包含系统消息、历史消息和用户当前输入的消息，数据结构是一个字典列表，每个字典有role和content两个键，role表示消息的角色，可以是"system"、"user"或"assistant"，content表示消息的内容，是一个字符串。
def build_messages(
    message: str,
    history: list[dict[str, str]] | None = None,
    context: str | None = None,
) -> list[dict[str, str]]:
    system_content = (
        "你是一名面向初学者的中文AI老师。"
        "回答时先给结论，再用一个生活化例子解释，"
        "控制在100字以内。"
    )

    if context:
        system_content += (
            "\n请仅根据以下产品资料回答产品事实。"
            "资料未提及的信息必须明确说不知道，不要猜测。"
            f"\n\n{context}"
        )
    else:
        system_content += (
            "\n当前没有检索到匹配的产品资料。"
            "如果用户询问具体产品事实，请明确说明"
            "知识库中没有相关信息，不要猜测。"
        )

    messages = [
        {
            "role": "system",
            "content": system_content,
        },
    ]

    if history:
        messages.extend(history)

    messages.append(
        {
            "role": "user",
            "content": message,
        }
    )

    return messages


def _prepare_tool_response(messages: list[dict]) -> tuple[str, str | None] | None:
    response = client.chat.completions.create(
        model="deepseek-flash",
        messages=messages,
        stream=False,
        tools=[ticket_tool],
    )

    choice = response.choices[0]
    reply = choice.message

    if reply.tool_calls:
        if choice.finish_reason != "tool_calls":
            raise IncompleteResponseError("工单查询指令未完整生成，请重试")
        messages.append(reply.model_dump(exclude_none=True))

        # 遍历工具调用，检查是否为lookup_ticket工具，并处理参数和返回结果·
        for tool_call in reply.tool_calls:
            if tool_call.function.name != "lookup_ticket":
                raise RuntimeError(f"未知工具: {tool_call.function.name}")

            #尝试解析工具调用的参数，如果解析失败则将arguments设置为None
            try:
                arguments = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                arguments = None

            #根据工具调用的参数获取ticket_id，如果参数不是字典类型则将ticket_id设置为None
            ticket_id = (
                arguments.get("ticket_id") if isinstance(arguments, dict) else None
            )
            #对ticket_id进行处理，去除首尾空格并转换为大写，如果ticket_id不是字符串类型或者为空，则返回错误信息，如果ticket_id不符合T-1024的格式，则返回错误信息，否则调用lookup_ticket函数查找票据信息，并将结果添加到messages列表中
            if isinstance(ticket_id, str):
                ticket_id = ticket_id.strip().upper()

            if not isinstance(ticket_id, str) or not ticket_id:
                result = {"error": "请提供工单编号"}
            elif not re.fullmatch(r"T-[0-9]{4}", ticket_id):
                result = {"error": "请输入类似 T-1024 的工单编号"}
            else:
                result = lookup_ticket(ticket_id)
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": json.dumps(result, ensure_ascii=False),
            })
        return None

    return reply.content or "", choice.finish_reason


def ask_deepseek(
    message: str,
    history: list[dict[str, str]] | None = None,
    context: str | None = None,
) -> str:
    messages = build_messages(message, history, context)
    answer = _prepare_tool_response(messages)
    if answer is not None:
        content, finish_reason = answer
    else:
        response = client.chat.completions.create(
            model="deepseek-flash",
            messages=messages,
            stream=False,
        )
        choice = response.choices[0]
        content = choice.message.content
        finish_reason = choice.finish_reason

    _check_finish_reason(finish_reason)
    if not content:
        raise IncompleteResponseError("模型未返回回复，请稍后重试")

    return content


class IncompleteResponseError(RuntimeError):
    """The model ended without a complete answer or tool request."""


def _check_finish_reason(finish_reason: str | None) -> None:
    if finish_reason == "length":
        raise IncompleteResponseError("回复达到长度上限，请缩短问题后重试")
    if finish_reason != "stop":
        raise IncompleteResponseError("回复未完整生成，请稍后重试")


def stream_deepseek(
    message: str,
    history: list[dict[str, str]] | None = None,
    context: str | None = None,
):

    messages = build_messages(message, history, context)
    answer = _prepare_tool_response(messages)
    if answer is not None:
        content, finish_reason = answer
        if content:
            yield content
        _check_finish_reason(finish_reason)
        if not content:
            raise IncompleteResponseError("模型未返回回复，请稍后重试")
        return

    response = client.chat.completions.create(
        model="deepseek-flash",
        messages=messages,
        stream=True,
    )

    finish_reason = None
    for chunk in response:
        if not chunk.choices:
            continue

        choice = chunk.choices[0]
        if choice.finish_reason is not None:
            finish_reason = choice.finish_reason

        content = choice.delta.content
        if content:
            yield content

    _check_finish_reason(finish_reason)
