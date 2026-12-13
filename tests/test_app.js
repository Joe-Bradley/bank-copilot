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

async function submitChat(terminalEvent) {
    const storage = new Map([[historyKey, JSON.stringify(previousHistory)]]);
    const messages = [];
    const input = { value: question, focus() {} };
    const button = { disabled: false };
    let submit;
    const elements = {
        "#chat-form": {
            querySelector: () => button,
            addEventListener: (_, handler) => { submit = handler; },
        },
        "#message-input": input,
        "#chat-messages": { appendChild: (element) => messages.push(element) },
        "#clear-history": { addEventListener() {} },
    };
    const events = [{ type: "answer", content: answer }];
    if (terminalEvent) events.push(terminalEvent);
    const chunks = events.map((event) => Buffer.from(JSON.stringify(event) + "\n"));
    // Split a Chinese character across reads to exercise incremental decoding.
    const firstChunk = chunks.shift();
    const splitAt = firstChunk.indexOf(Buffer.from("工")) + 1;
    chunks.unshift(firstChunk.subarray(0, splitAt), firstChunk.subarray(splitAt));

    runInNewContext(app, {
        document: {
            querySelector: (selector) => elements[selector],
            createElement: () => ({ classList: { add() {} } }),
        },
        localStorage: {
            getItem: (key) => storage.get(key),
            setItem: (key, value) => storage.set(key, value),
        },
        fetch: async () => ({
            ok: true,
            body: {
                getReader: () => ({
                    async read() {
                        const value = chunks.shift();
                        return { value, done: value === undefined };
                    },
                }),
            },
        }),
        TextDecoder,
        console: { error() {} },
    });

    await submit({ preventDefault() {} });
    assert.equal(button.disabled, false);
    return {
        bubble: messages[messages.length - 1].textContent,
        history: JSON.parse(storage.get(historyKey)),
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

    const failed = await submitChat({ type: "error", message: "回复达到长度上限" });
    assert.equal(failed.bubble, "AI：" + answer + "\n[回复达到长度上限]");
    assert.deepEqual(failed.history, previousHistory);

    const interrupted = await submitChat();
    assert.equal(interrupted.bubble, "AI：" + answer + "\n[回复中断，请稍后重试]");
    assert.deepEqual(interrupted.history, previousHistory);

    console.log("3 chat stream scenarios passed");
}

runTests().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
