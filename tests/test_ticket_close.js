const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const script = readFileSync(join(__dirname, "../static/ticket-close.js"), "utf8");
const storage = new Map();
const confirmation = { confirmation_id: "original", ticket_id: "T-1025" };
const submittedIds = [];

function loadPage({ expired = false } = {}) {
    const element = () => ({
        addEventListener(event, handler) { this[event] = handler; },
    });
    const form = element();
    const input = { ...element(), value: "T-1025" };
    const confirm = element();
    const status = {};
    const details = {};
    form.querySelector = () => ({});
    form.closest = () => details;
    const elements = {
        "#ticket-close-form": form,
        "#ticket-close-id": input,
        "#ticket-close-confirm": confirm,
        "#ticket-close-status": status,
    };

    runInNewContext(script, {
        document: { querySelector: (selector) => elements[selector] },
        sessionStorage: {
            getItem: (key) => storage.get(key) ?? null,
            setItem: (key, value) => storage.set(key, value),
            removeItem: (key) => storage.delete(key),
        },
        async fetch(url, options) {
            if (url === "/tickets/close/preview") {
                return { ok: true, json: async () => confirmation };
            }
            assert.equal(url, "/tickets/close/confirm");
            submittedIds.push(JSON.parse(options.body).confirmation_id);
            if (submittedIds.length === 1) {
                throw new Error("Simulated connection loss");
            }
            if (expired) {
                return {
                    ok: false,
                    status: 409,
                    json: async () => ({ detail: "确认已失效，请重新预览" }),
                };
            }
            return {
                ok: true,
                json: async () => ({ ticket_id: "T-1025", status: "已关闭" }),
            };
        },
    });
    return { form, confirm, status, details };
}

async function testRetryAfterRefresh() {
    const firstPage = loadPage();
    await firstPage.form.submit({ preventDefault() {} });
    assert.equal(storage.size, 0);
    await firstPage.confirm.click();
    assert.match(firstPage.status.textContent, /关闭结果未确认/);
    assert.equal(storage.size, 1);

    const refreshedPage = loadPage();
    assert.equal(refreshedPage.details.open, true);
    assert.equal(refreshedPage.confirm.textContent, "重试确认 T-1025");
    assert.deepEqual(submittedIds, ["original"]);
    await refreshedPage.confirm.click();

    assert.deepEqual(submittedIds, ["original", "original"]);
    assert.equal(refreshedPage.status.textContent, "T-1025 已关闭");
    assert.equal(refreshedPage.confirm.hidden, true);
    assert.equal(storage.size, 0);
    console.log("Ticket confirmation retry after refresh passed");
}

async function testExpiredRetry() {
    const page = loadPage({ expired: true });
    await page.form.submit({ preventDefault() {} });
    await page.confirm.click();

    assert.equal(page.status.textContent, "确认已失效，请重新预览");
    assert.equal(page.confirm.hidden, true);
    assert.equal(storage.size, 0);
    console.log("Expired confirmation handling passed");
}

testRetryAfterRefresh().then(testExpiredRetry).catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
