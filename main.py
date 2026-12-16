import json
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Path as PathParam, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import APIError
from pydantic import BaseModel, Field

from knowledge_documents import KnowledgeKind
from llm import ChatProgress, IncompleteResponseError, ask_deepseek, stream_deepseek
from request_trace import RequestTraceMiddleware, internal_server_error, logger, mark_first_answer, request_id
from retrieval import ProductSource, retrieve_product_context
from ticket_auth import OptionalTicketOperator, RequiredTicketOperator
from ticket_tools import TicketCloseError, close_ticket, list_ticket_close_audit, prepare_ticket_close

#在找到 main.py 所在的文件夹，并把它保存为 BASE_DIR
BASE_DIR = Path(__file__).resolve().parent

#创建一个 FastAPI 应用，并把它保存到变量 app 中
app = FastAPI()
app.add_middleware(RequestTraceMiddleware)
app.add_exception_handler(Exception, internal_server_error)

class TicketCloseRequest(BaseModel):
    ticket_id: str = Field(pattern=r"^T-[0-9]{4}$")


class TicketCloseConfirmation(BaseModel):
    confirmation_id: str


@app.post("/tickets/close/preview")
def preview_ticket_close(request: TicketCloseRequest, operator: RequiredTicketOperator):
    try:
        return prepare_ticket_close(request.ticket_id, operator)
    except TicketCloseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/tickets/close/confirm")
def confirm_ticket_close(request: TicketCloseConfirmation, operator: RequiredTicketOperator):
    try:
        return close_ticket(request.confirmation_id, operator)
    except TicketCloseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get("/tickets/{ticket_id}/close-audit")
def get_ticket_close_audit(
    operator: RequiredTicketOperator, response: Response,
    ticket_id: str = PathParam(pattern=r"^T-[0-9]{4}$"),
):
    try:
        response.headers["Cache-Control"] = "no-store"
        return list_ticket_close_audit(ticket_id, operator)
    except TicketCloseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


#这段代码是把项目里的 static 文件夹开放给浏览器访问
app.mount(
    "/static",
    StaticFiles(directory=BASE_DIR / "static"),
    name="static",
)


#主页
@app.get("/")
def home():
    return FileResponse(BASE_DIR / "static" / "index.html")


#获取favicon.ico 图标
@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(BASE_DIR / "static" / "favicon.ico")

class ChatResponse(BaseModel):
    answer: str
    sources: list[ProductSource] = Field(default_factory=list)

#定义ChatMessage，有role和content两个属性，role只能是"user"或者"assistant"，content是字符串，长度在1到500之间
class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=500)

#定义ChatRequest类，有message、user_name和history三个属性，message是字符串，长度在1到500之间，user_name是字符串，默认值为"用户"，长度在1到50之间，history是一个ChatMessage对象的列表，最大长度为10
class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    user_name: str = Field(default="用户", min_length=1, max_length=50)

    # history是一个ChatMessage对象的列表，最大长度为10
    history: list[ChatMessage] = Field(default_factory=list, max_length=10)
    knowledge_kind: KnowledgeKind | None = None


#定义一个POST请求的路由/chat，返回类型为ChatResponse
#传入message、user_name和history三个参数，返回answer
@app.post("/chat", response_model=ChatResponse, response_model_exclude_defaults=True)
def chat(request: ChatRequest, operator: OptionalTicketOperator, response: Response):

    #取出请求中的message，并去掉首尾空格
    message = request.message.strip()

    #如果message为空，抛出HTTPException异常，状态码为400，提示"message cannot be blank"
    if not message:
        raise HTTPException(
            status_code=400,
            detail="message cannot be blank",
        )

    #取出请求中的history和context
    #item.model_dump()就是把item对象转换为字典
    #history的类型是list[dict[str, str]]是因为item.model_dump()就是把item对象转换为字典
    #每个字典有两个键，role和content，分别对应ChatMessage对象的role和content属性
    history = [item.model_dump() for item in request.history]


    product_context = retrieve_product_context(
        message,
        history=history,
        kind=request.knowledge_kind,
    )

    #调用ask_deepseek函数，传入message、history和context，获取answer
    try:
        answer = ask_deepseek(
            message,
            history,
            product_context.context,
            operator=operator,
        )

    #如果调用ask_deepseek函数时发生APIError异常，抛出HTTPException异常，状态码为502，提示"大模型服务暂时不可用"
    except APIError as exc:
        logger.warning("request_id=%s chat_failed error=%s", request_id.get(), type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="大模型服务暂时不可用",
        ) from exc
    except IncompleteResponseError as exc:
        logger.warning("request_id=%s chat_failed error=%s", request_id.get(), type(exc).__name__)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    #返回ChatResponse对象，answer属性为"{request.user_name}，{answer}"，即在answer前加上用户的名字
    response.headers["Cache-Control"] = "no-store"
    return ChatResponse(answer=f"{request.user_name}，{answer}", sources=product_context.sources)



@app.post("/chat/stream")
def chat_stream(
    request: ChatRequest, http_request: Request, operator: OptionalTicketOperator, progress: bool = False,
):
    message = request.message.strip()

    if not message:
        raise HTTPException(
            status_code=400,
            detail="message cannot be blank",
        )

    history = [item.model_dump() for item in request.history]
    product_context = retrieve_product_context(message, history=history, kind=request.knowledge_kind)
    http_request.state.stream_outcome = "interrupted"

    def response_stream():
        try:
            for content in stream_deepseek(
                message, history, product_context.context, include_progress=progress, operator=operator,
            ):
                if isinstance(content, ChatProgress):
                    event = {"type": "progress", "stage": content.value}
                else:
                    event = {"type": "answer", "content": content}
                    mark_first_answer(http_request)
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except (APIError, IncompleteResponseError) as exc:
            http_request.state.stream_outcome = "error"
            logger.warning("request_id=%s chat_stream_failed error=%s", request_id.get(), type(exc).__name__)
            error_message = str(exc) if isinstance(exc, IncompleteResponseError) else "大模型服务暂时不可用"
            yield json.dumps(
                {"type": "error", "message": error_message},
                ensure_ascii=False,
            ) + "\n"
        except Exception as exc:
            http_request.state.stream_outcome = "error"
            logger.error("request_id=%s chat_stream_failed error=%s", request_id.get(), type(exc).__name__)
            yield json.dumps(
                {"type": "error", "message": "回复中断，请稍后重试"}, ensure_ascii=False,
            ) + "\n"
        else:
            http_request.state.stream_outcome = "success"
            event = {"type": "done"}
            if product_context.sources:
                event["sources"] = [source.model_dump() for source in product_context.sources]
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        # 它会把 Python 字符串编码成 UTF-8 字节；浏览器收到字节后才解码。所以你看到 Uint8Array(159)，下一步才得到刚才那段中文 chunk。
        response_stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/health")
def health():
    return {"status": "ok", "service": "bank-copilot"}


@app.get("/greet/{name}")
def greet(name: str, language: str = "zh"):
    if language == "en":
        return {"message": f"Hello, {name}"}
    return {"message": f"你好，{name}"}
