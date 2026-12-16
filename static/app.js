const chatForm = document.querySelector("#chat-form");
const messageInput = document.querySelector("#message-input");
const chatMessages = document.querySelector("#chat-messages");
const submitButton = chatForm.querySelector('button[type="submit"]');
const stopButton = document.querySelector("#stop-chat");
const chatTicketToken = document.querySelector("#ticket-access-token");
const clearHistoryButton = document.querySelector(
    "#clear-history",
);

const savedHistory = localStorage.getItem(
    "bankCopilotHistory",
);

//去浏览器里面的localStorage里面取出bankCopilotHistory的值，如果有值就解析成数组，如果没有值就初始化为空数组
const publicHistory = savedHistory
    ? JSON.parse(savedHistory)
    : [];
let conversationHistory = publicHistory;
let chatCredential = "";
let activeRequest = null;

/**
 * 添加消息到聊天窗口
 * @param {string} role - 消息的角色，
 * "user"表示用户，"assistant"表示AI助手
 * @param {string} content - 消息的内容
 * @param {Array<{file: string, section: string}>} sources - 知识库出处
 * @returns {HTMLElement} - 创建的消息元素
 */
function addMessage(role, content, sources) {
    const messageElement = document.createElement("p");
    const label = role === "user"
        ? "你"
        : "AI";

    // 为消息元素添加CSS类，可能是"user-message"或"assistant-message"，用于不同的样式
    messageElement.classList.add(
        "message",
        `${role}-message`,
    );

    // 设置消息元素的文本内容
    messageElement.textContent = `${label}：${content}${formatSources(sources)}`;

    // 将消息元素添加到聊天消息容器中
    chatMessages.appendChild(messageElement);

    // 滚动聊天窗口到最新消息
    scrollToLatest();

    return messageElement;
}

function formatSources(sources) {
    if (!sources?.length) return "";

    const references = sources.map(({ file, section, page }) => {
        const location = page ? `${section}（第 ${page} 页）` : section;
        return `${file} → ${location}`;
    });
    return "\n\n参考资料：\n" + references.join("\n");
}

/**
 * 滚动聊天窗口到最新消息
*/
function scrollToLatest() {
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

/**
 * 初始化聊天窗口，加载历史消息
 */
for (const item of conversationHistory) {
    addMessage(item.role, item.content, item.sources);
}

function updateChatCredential() {
    const token = chatTicketToken.value.trim();
    if (token === chatCredential) return;

    activeRequest?.abort();
    chatCredential = token;
    conversationHistory = token ? [] : publicHistory;
    chatMessages.replaceChildren();
    if (!conversationHistory.length) {
        addMessage("assistant", "你好，请问有什么可以帮助你？");
    }
    for (const item of conversationHistory) {
        addMessage(item.role, item.content, item.sources);
    }
}

chatTicketToken.addEventListener("input", updateChatCredential);

/**
 * 清除聊天历史记录
 */
clearHistoryButton.addEventListener("click", () => {
    activeRequest?.abort();
    publicHistory.length = 0;
    conversationHistory.length = 0;
    localStorage.removeItem("bankCopilotHistory");
    window.location.reload();
});

stopButton.addEventListener("click", () => activeRequest?.abort());

/**
 * 处理聊天表单提交事件
 */

//event就是submit事件对象
//async就是异步函数
chatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    updateChatCredential();

    // 如果正在发送消息，则直接返回，避免重复发送
    if (activeRequest) {
        return;
    }

    // 获取用户输入的消息，并去掉首尾空格
    const message = messageInput.value.trim();

    // 如果消息为空，则直接返回，避免发送空消息
    if (!message) {
        return;
    }

    // 设置发送状态，禁用提交按钮，防止重复发送
    const token = chatCredential;
    const controller = new AbortController();
    activeRequest = controller;
    submitButton.disabled = true;
    submitButton.hidden = true;
    stopButton.hidden = false;

    // 将用户消息添加到聊天窗口
    addMessage("user", message);

    // 将AI助手的消息添加到聊天窗口，初始内容为"正在思考……"
    const assistantMessageElement = addMessage(
        "assistant",
        "正在思考……",
    );

    // 清空输入框
    messageInput.value = "";


    let assistantAnswer = "";
    let sources = [];
    let reader;
    let requestReference = "";

    // 发送消息到服务器，并处理响应
    try {
        // 发送POST请求到服务器的/chat/stream接口，传递用户消息和历史对话
        const response = await fetch("/chat/stream?progress=true", {
            method: "POST",
            signal: controller.signal,
            headers: {
                "Content-Type": "application/json",
                ...(token && { Authorization: "Bearer " + token }),
            },
            // 将用户消息和历史对话转换为JSON字符串作为请求体发送
            body: JSON.stringify({
                message: message,
                // 只保留最近10条历史对话，避免请求体过大
                history: conversationHistory.slice(-10).map(({ role, content }) => ({ role, content })),
            }),
        });
        controller.signal.throwIfAborted();
        const requestId = response.headers.get("X-Request-ID");
        if (requestId) requestReference = "\n请求编号：" + requestId;

        // 如果响应状态码不是200，则抛出错误
        if (response.status === 401) {
            assistantMessageElement.textContent = "AI：请检查工单管理中的访问令牌。";
            return;
        }
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }

        // 如果响应体为空，则抛出错误
        if (!response.body) {
            throw new Error("响应中没有可读取的内容");
        }

        // 获取响应体的可读流，并创建文本解码器
        reader = response.body.getReader();
        const decoder = new TextDecoder();

        let buffer = "";
        let hasError = false;
        let isComplete = false;

        function handleLine(line) {
            if (!line) return;
            const event = JSON.parse(line);
            if (event.type === "answer") {
                assistantAnswer += event.content;
                assistantMessageElement.textContent = "AI：" + assistantAnswer;
            } else if (event.type === "progress") {
                if (!assistantAnswer && event.stage === "querying_tickets") {
                    assistantMessageElement.textContent = "AI：正在查询工单……";
                }
            } else if (event.type === "error") {
                hasError = true;
                assistantMessageElement.textContent = "AI：" + assistantAnswer + "\n[" + event.message + "]" + requestReference;
            } else if (event.type === "done") {
                sources = event.sources ?? [];
                isComplete = true;
            } else {
                throw new Error("未知的响应类型");
            }
            scrollToLatest();
        }

        // 循环读取响应体的流，直到读取完毕
        while (!isComplete && !hasError) {

            // 请求读取一块数据，如果读取完毕，则done为true，否则为false
            const { value, done } = await reader.read();
            controller.signal.throwIfAborted();

            // 如果读取完毕，则跳出循环
            if (done) {
                break;
            }

            // 将读取到的数据解码为字符串
            const chunk = decoder.decode(value, {
                stream: true,
            });

            // 缓存文字，只处理以换行符结尾的完整消息
            buffer += chunk;
            let newlineIndex = buffer.indexOf("\n");
            while (newlineIndex !== -1) {
                const line = buffer.slice(0, newlineIndex);
                buffer = buffer.slice(newlineIndex + 1);
                handleLine(line);
                //main中自定义了\n
                newlineIndex = buffer.indexOf("\n");
            }
        }

        buffer += decoder.decode();
        if (buffer) {
            throw new Error("响应消息不完整");
        }

        // 出错时展示提示，但不保存这一轮对话
        if (hasError) return;
        if (!isComplete) {
            throw new Error("未收到回复完成事件");
        }

        assistantMessageElement.textContent = "AI：" + assistantAnswer + formatSources(sources);
        scrollToLatest();

        // 将用户消息和AI助手的回答添加到历史对话中
        conversationHistory.push(
            {
                role: "user",
                content: message,
            },
            {
                role: "assistant",
                content: assistantAnswer,
                ...(sources.length && { sources }),
            },
        );

        // 如果历史对话超过10条，则删除最早的对话，保持最近10条
        if (conversationHistory.length > 10) {
            conversationHistory.splice(
                0,
                conversationHistory.length - 10,
            );
        }

        // 将历史对话保存到浏览器的localStorage中，键名为"bankCopilotHistory"，值为JSON字符串
        if (!token) {
            localStorage.setItem(
                "bankCopilotHistory",
                JSON.stringify(conversationHistory),
            );
        }
    } catch (error) {
        if (controller.signal.aborted) {
            assistantMessageElement.textContent = assistantAnswer
                ? "AI：" + assistantAnswer + "\n[已停止生成]"
                : "AI：已停止生成";
        } else {
            assistantMessageElement.textContent = (assistantAnswer
                ? "AI：" + assistantAnswer + "\n[回复中断，请稍后重试]"
                : "AI：请求失败，请稍后重试") + requestReference;
            console.error(error);
        }
        scrollToLatest();
    } finally {
        reader?.releaseLock();
        activeRequest = null;
        stopButton.hidden = true;
        submitButton.hidden = false;
        submitButton.disabled = false;
        messageInput.focus();
    }
});
