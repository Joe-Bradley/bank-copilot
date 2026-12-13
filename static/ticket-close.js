const closeForm = document.querySelector("#ticket-close-form");
const ticketInput = document.querySelector("#ticket-close-id");
const confirmClose = document.querySelector("#ticket-close-confirm");
const closeStatus = document.querySelector("#ticket-close-status");
const auditButton = document.querySelector("#ticket-close-audit-button");
const auditStatus = document.querySelector("#ticket-close-audit-status");
const auditList = document.querySelector("#ticket-close-audit-list");
const previewClose = closeForm.querySelector('button[type="submit"]');
const ticketAccessToken = document.querySelector("#ticket-access-token");
let pendingClose = null;
let auditRequestId = 0;
const pendingCloseKey = "bankCopilotPendingClose";
const ticketIdPattern = /^T-[0-9]{4}$/;

function saveCloseRetry(pending) {
    try {
        if (pending) {
            sessionStorage.setItem(pendingCloseKey, JSON.stringify(pending));
        } else {
            sessionStorage.removeItem(pendingCloseKey);
        }
    } catch {
        // Retry remains available in memory when browser storage is disabled.
    }
}

function showCloseRetry() {
    ticketInput.value = pendingClose.ticket_id;
    confirmClose.textContent = "重试确认 " + pendingClose.ticket_id;
    confirmClose.hidden = false;
    closeStatus.textContent = "关闭结果未确认，请用原凭证重试。";
}

try {
    const saved = JSON.parse(sessionStorage.getItem(pendingCloseKey));
    if (saved?.confirmation_id && saved?.ticket_id) {
        pendingClose = saved;
        closeForm.closest("details").open = true;
        showCloseRetry();
    }
} catch {
    // An unavailable or invalid stored value should not block a new preview.
}

async function requestTicketJson(url, options) {
    const token = ticketAccessToken.value.trim();
    const response = await fetch(url, {
        ...options,
        headers: { ...options.headers, ...(token && { Authorization: "Bearer " + token }) },
    });
    const result = await response.json();
    if (!response.ok) {
        const error = new Error(typeof result.detail === "string" ? result.detail : "请求失败，请重试");
        error.status = response.status;
        throw error;
    }
    return result;
}

function postTicketClose(action, data) {
    return requestTicketJson("/tickets/close/" + action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
    });
}

async function loadCloseAudit(ticketId) {
    const requestId = ++auditRequestId;
    auditList.replaceChildren();
    if (!ticketIdPattern.test(ticketId)) {
        auditStatus.textContent = "请输入类似 T-1025 的工单编号";
        return;
    }

    auditStatus.textContent = "正在查询关单记录…";
    try {
        const records = await requestTicketJson(`/tickets/${ticketId}/close-audit`, { cache: "no-store" });
        if (requestId !== auditRequestId) return;

        const entries = records.map((record) => {
            const entry = document.createElement("li");
            const closedAt = document.createElement("time");
            closedAt.dateTime = record.closed_at;
            closedAt.textContent = new Date(record.closed_at).toLocaleString("zh-CN", {
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short",
            });
            entry.append(
                `${record.previous_status} → ${record.new_status} · `,
                closedAt,
                ` · 操作者 ${record.operator_id ?? "未登记"}`,
            );
            return entry;
        });
        auditList.replaceChildren(...entries);
        auditStatus.textContent = entries.length ? `${ticketId} 的关单记录` : `${ticketId} 暂无关单记录`;
    } catch (error) {
        if (requestId !== auditRequestId) return;
        auditStatus.textContent = error.status ? error.message : "关单记录加载失败，请重试。";
    }
}

auditButton.addEventListener("click", () => loadCloseAudit(ticketInput.value.trim().toUpperCase()));

ticketAccessToken.addEventListener("input", () => {
    auditRequestId++;
    auditList.replaceChildren();
    auditStatus.textContent = "";
    closeStatus.textContent = "";
});

ticketInput.addEventListener("input", () => {
    saveCloseRetry(null);
    pendingClose = null;
    confirmClose.hidden = true;
    closeStatus.textContent = "";
    auditRequestId++;
    auditList.replaceChildren();
    auditStatus.textContent = "";
});

closeForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (previewClose.disabled) return;

    saveCloseRetry(null);
    pendingClose = null;
    confirmClose.hidden = true;
    closeStatus.textContent = "";
    const ticketId = ticketInput.value.trim().toUpperCase();
    if (!ticketIdPattern.test(ticketId)) {
        closeStatus.textContent = "请输入类似 T-1025 的工单编号";
        return;
    }

    previewClose.disabled = ticketInput.disabled = ticketAccessToken.disabled = true;
    try {
        pendingClose = await postTicketClose("preview", { ticket_id: ticketId });
        confirmClose.textContent = "确认关闭 " + pendingClose.ticket_id;
        confirmClose.hidden = false;
    } catch (error) {
        closeStatus.textContent = error.message;
    } finally {
        previewClose.disabled = ticketInput.disabled = ticketAccessToken.disabled = false;
    }
});

confirmClose.addEventListener("click", async () => {
    if (!pendingClose || confirmClose.disabled) return;

    const confirmationId = pendingClose.confirmation_id;
    saveCloseRetry(pendingClose);
    previewClose.disabled = ticketInput.disabled = confirmClose.disabled = ticketAccessToken.disabled = true;
    try {
        const result = await postTicketClose("confirm", { confirmation_id: confirmationId });
        pendingClose = null;
        saveCloseRetry(null);
        confirmClose.hidden = true;
        closeStatus.textContent = result.ticket_id + " " + result.status;
        void loadCloseAudit(result.ticket_id);
    } catch (error) {
        if (error.status === 409 || error.status === 422) {
            pendingClose = null;
            saveCloseRetry(null);
            confirmClose.hidden = true;
            closeStatus.textContent = error.message;
        } else {
            showCloseRetry();
            if (error.status === 401 || error.status === 403) {
                closeStatus.textContent = error.message;
            }
        }
    } finally {
        previewClose.disabled = ticketInput.disabled = confirmClose.disabled = ticketAccessToken.disabled = false;
    }
});
