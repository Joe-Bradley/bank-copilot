const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

const script = readFileSync(join(__dirname, "../static/ticket-close.js"), "utf8");
const storage = new Map();
const confirmation = { confirmation_id: "original", ticket_id: "T-1025" };
const submittedIds = [];
const closedAt = "2026-12-13T06:00:00+00:00";
const auditRecords = [{
    previous_status: "已完成", new_status: "已关闭", closed_at: closedAt, operator_id: "u_42",
}];

function loadPage({ expired = false, getAudit = async () => auditRecords } = {}) {
    const element = () => ({
        children: [],
        addEventListener(event, handler) { this[event] = handler; },
        append(...children) { this.children.push(...children); },
        replaceChildren(...children) { this.children = children; },
    });
    const form = element();
    const input = { ...element(), value: "T-1025" };
    const confirm = element();
    const status = {};
    const auditButton = element();
    const auditStatus = {};
    const auditList = element();
    const details = {};
    form.querySelector = () => ({});
    form.closest = () => details;
    const elements = {
        "#ticket-access-token": { ...element(), value: "test-token" },
        "#ticket-close-form": form,
        "#ticket-close-id": input,
        "#ticket-close-confirm": confirm,
        "#ticket-close-status": status,
        "#ticket-close-audit-button": auditButton,
        "#ticket-close-audit-status": auditStatus,
        "#ticket-close-audit-list": auditList,
    };

    runInNewContext(script, {
        document: { querySelector: (selector) => elements[selector], createElement: element },
        sessionStorage: {
            getItem: (key) => storage.get(key) ?? null,
            setItem: (key, value) => storage.set(key, value),
            removeItem: (key) => storage.delete(key),
        },
        async fetch(url, options) {
            assert.equal(options.headers.Authorization, "Bearer test-token");
            if (url === "/tickets/close/preview") {
                return { ok: true, json: async () => confirmation };
            }
            if (url.endsWith("/close-audit")) {
                assert.equal(options.cache, "no-store");
                return { ok: true, json: () => getAudit(url) };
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
    return { form, input, confirm, status, details, auditButton, auditStatus, auditList };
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
    await new Promise(setImmediate);
    assert.equal(refreshedPage.auditStatus.textContent, "T-1025 的关单记录");
    assert.equal(refreshedPage.auditList.children[0].children[0], "已完成 → 已关闭 · ");
    assert.equal(refreshedPage.auditList.children[0].children[1].dateTime, closedAt);
    assert.equal(refreshedPage.auditList.children[0].children[2], " · 操作者 u_42");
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

async function testOlderAuditResponseDoesNotReplaceCurrentTicket() {
    let resolveFirst;
    const firstResponse = new Promise((resolve) => { resolveFirst = resolve; });
    const page = loadPage({
        getAudit: async (url) => url.includes("T-1025") ? firstResponse : [],
    });
    const firstQuery = page.auditButton.click();
    page.input.value = " t-1024 ";
    page.input.input();
    await page.auditButton.click();
    resolveFirst(auditRecords);
    await firstQuery;

    assert.equal(page.auditStatus.textContent, "T-1024 暂无关单记录");
    assert.equal(page.auditList.children.length, 0);
    console.log("Stale audit response handling passed");
}

async function testAuditFailureKeepsCloseConfirmation() {
    const page = loadPage({ getAudit: async () => { throw new Error("Network error"); } });
    await page.form.submit({ preventDefault() {} });
    await page.auditButton.click();
    assert.equal(page.auditStatus.textContent, "关单记录加载失败，请重试。");
    assert.equal(page.confirm.textContent, "确认关闭 T-1025");
    assert.equal(page.confirm.hidden, false);
    console.log("Audit query failure handling passed");
}

testRetryAfterRefresh()
    .then(testExpiredRetry)
    .then(testOlderAuditResponseDoesNotReplaceCurrentTicket)
    .then(testAuditFailureKeepsCloseConfirmation)
    .catch((error) => {
        console.error(error);
        process.exitCode = 1;
    });
