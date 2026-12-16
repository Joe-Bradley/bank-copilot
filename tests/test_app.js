const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const app = readFileSync(join(__dirname, "../static/app.js"), "utf8");
const historyKey = "bankCopilotHistory";
const previousHistory = [
    { role: "user", content: "你好" },
    { role: "assistant", content: "你好！" },
];
const question = "查一下 T-1024";
const answer = "工单 T-1024 正在处理中。";
const requestId = "a1b2c3";
const requestReference = "\n请求编号：" + requestId;

async function submitChat(terminalEvent, {
    withProgress = false, stopAt = null, token = "", savedHistory = previousHistory,
    message = question, reply = answer,
} = {}) {
    const storage = new Map([[historyKey, JSON.stringify(savedHistory)]]);
    const messages = [];
    const seenBubbles = [];
    const input = { value: message, focus() {} };
    const button = { disabled: false };
    const stopButton = {
        hidden: true,
        addEventListener(event, handler) { this[event] = handler; },
    };
    let submit;
    let released = false;
    const elements = {
        "#chat-form": {
            querySelector: () => button,
            addEventListener: (_, handler) => { submit = handler; },
        },
        "#message-input": input,
        "#stop-chat": stopButton,
        "#chat-messages": {
            appendChild: (element) => messages.push(element),
            replaceChildren() { messages.length = 0; },
        },
        "#ticket-access-token": { value: token, addEventListener() {} },
        "#clear-history": { addEventListener() {} },
    };
    const events = [{ type: "answer", content: reply }];
    if (terminalEvent) events.push(terminalEvent);
    const chunks = events.map((event) => Buffer.from(JSON.stringify(event) + "\n"));
    // Split a Chinese character across reads to exercise incremental decoding.
    const firstChunk = chunks.shift();
    const splitAt = firstChunk.indexOf(Buffer.from(reply[0])) + 1;
    chunks.unshift(firstChunk.subarray(0, splitAt), firstChunk.subarray(splitAt));
    if (withProgress) {
        chunks.unshift(Buffer.from('{"type":"progress","stage":"querying_tickets"}\n'));
    }

    function stopRequest(signal) {
        return new Promise((_, reject) => {
            signal.addEventListener("abort", () => reject(signal.reason), { once: true });
            stopButton.click();
            assert.equal(signal.aborted, true);
        });
    }

    runInNewContext(app, {
        document: {
            querySelector: (selector) => elements[selector],
            createElement: () => ({ classList: { add() {} } }),
        },
        localStorage: {
            getItem: (key) => storage.get(key),
            setItem: (key, value) => storage.set(key, value),
        },
        fetch: async (url, { signal, headers, body }) => {
            assert.equal(url, "/chat/stream?progress=true");
            assert.equal(headers.Authorization, token ? "Bearer " + token : undefined);
            assert.deepEqual(JSON.parse(body).history, token ? [] : savedHistory.map(
                ({ role, content }) => ({ role, content }),
            ));
            assert.equal(button.hidden, true);
            assert.equal(stopButton.hidden, false);
            if (stopAt === "headers") return stopRequest(signal);
            return {
                ok: true,
                headers: new Map([["X-Request-ID", requestId]]),
                body: {
                    getReader: () => ({
                        async read() {
                            const bubble = messages[messages.length - 1].textContent;
                            seenBubbles.push(bubble);
                            if (stopAt === "partial-answer" && bubble === "AI：" + reply) {
                                return stopRequest(signal);
                            }
                            const value = chunks.shift();
                            return { value, done: value === undefined };
                        },
                        releaseLock() { released = true; },
                    }),
                },
            };
        },
        AbortController,
        TextDecoder,
        console: { error() {} },
    });

    const restoredBubbles = messages.map((element) => element.textContent);
    await submit({ preventDefault() {} });
    assert.equal(button.disabled, false);
    assert.equal(button.hidden, false);
    assert.equal(stopButton.hidden, true);
    assert.equal(released, stopAt !== "headers");
    return {
        bubble: messages[messages.length - 1].textContent,
        history: JSON.parse(storage.get(historyKey)),
        seenBubbles,
        restoredBubbles,
    };
}

async function runTests() {
    const completed = await submitChat({ type: "done" });
    assert.equal(completed.bubble, "AI：" + answer);
    assert.deepEqual(completed.history, [
        ...previousHistory,
        { role: "user", content: question },
        { role: "assistant", content: answer },
    ]);

    const authenticated = await submitChat({ type: "done" }, { token: "test-token" });
    assert.equal(authenticated.bubble, "AI：" + answer);
    assert.deepEqual(authenticated.history, previousHistory);

    const failed = await submitChat({ type: "error", message: "回复达到长度上限" });
    assert.equal(failed.bubble, "AI：" + answer + "\n[回复达到长度上限]" + requestReference);
    assert.deepEqual(failed.history, previousHistory);

    const interrupted = await submitChat();
    assert.equal(interrupted.bubble, "AI：" + answer + "\n[回复中断，请稍后重试]" + requestReference);
    assert.deepEqual(interrupted.history, previousHistory);

    const progressing = await submitChat({ type: "done" }, { withProgress: true });
    assert.deepEqual(progressing.seenBubbles.slice(0, 2), ["AI：正在思考……", "AI：正在查询工单……"]);
    assert.equal(progressing.bubble, "AI：" + answer);
    assert.deepEqual(progressing.history, completed.history);

    const stoppedBeforeReply = await submitChat({ type: "done" }, { stopAt: "headers" });
    assert.equal(stoppedBeforeReply.bubble, "AI：已停止生成");
    assert.deepEqual(stoppedBeforeReply.history, previousHistory);

    const stoppedAfterPartial = await submitChat({ type: "done" }, { stopAt: "partial-answer" });
    assert.equal(stoppedAfterPartial.bubble, "AI：" + answer + "\n[已停止生成]");
    assert.deepEqual(stoppedAfterPartial.history, previousHistory);

    const sources = [{ file: "knowledge/products.md", section: "星河成长账户" }];
    const productReply = "最低起存金额为100元。";
    const sourced = await submitChat({ type: "done", sources }, {
        message: "星河成长账户的起存金额是多少？", reply: productReply,
    });
    assert.equal(sourced.bubble, "AI：" + productReply + "\n\n参考资料：\nknowledge/products.md → 星河成长账户");
    assert.deepEqual(sourced.history.at(-1), { role: "assistant", content: productReply, sources });

    const reloaded = await submitChat({ type: "done" }, { savedHistory: sourced.history });
    assert.equal(reloaded.restoredBubbles.at(-1), sourced.bubble);

    console.log("9 chat stream scenarios passed");
}

runTests().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
