const closeForm = document.querySelector("#ticket-close-form");
const ticketInput = document.querySelector("#ticket-close-id");
const confirmClose = document.querySelector("#ticket-close-confirm");
const closeStatus = document.querySelector("#ticket-close-status");
const previewClose = closeForm.querySelector('button[type="submit"]');
let pendingClose = null;
const pendingCloseKey = "bankCopilotPendingClose";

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

async function postTicketClose(action, data) {
    const response = await fetch("/tickets/close/" + action, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) {
        const error = new Error(typeof result.detail === "string" ? result.detail : "请求失败，请重试");
        error.status = response.status;
        throw error;
    }
    return result;
}

ticketInput.addEventListener("input", () => {
    saveCloseRetry(null);
    pendingClose = null;
    confirmClose.hidden = true;
    closeStatus.textContent = "";
});

closeForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (previewClose.disabled) return;

    saveCloseRetry(null);
    pendingClose = null;
    confirmClose.hidden = true;
    closeStatus.textContent = "";
    const ticketId = ticketInput.value.trim().toUpperCase();
    if (!/^T-[0-9]{4}$/.test(ticketId)) {
        closeStatus.textContent = "请输入类似 T-1025 的工单编号";
        return;
    }

    previewClose.disabled = ticketInput.disabled = true;
    try {
        pendingClose = await postTicketClose("preview", { ticket_id: ticketId });
        confirmClose.textContent = "确认关闭 " + pendingClose.ticket_id;
        confirmClose.hidden = false;
    } catch (error) {
        closeStatus.textContent = error.message;
    } finally {
        previewClose.disabled = ticketInput.disabled = false;
    }
});

confirmClose.addEventListener("click", async () => {
    if (!pendingClose || confirmClose.disabled) return;

    const confirmationId = pendingClose.confirmation_id;
    saveCloseRetry(pendingClose);
    previewClose.disabled = ticketInput.disabled = confirmClose.disabled = true;
    try {
        const result = await postTicketClose("confirm", { confirmation_id: confirmationId });
        pendingClose = null;
        saveCloseRetry(null);
        confirmClose.hidden = true;
        closeStatus.textContent = result.ticket_id + " " + result.status;
    } catch (error) {
        if (error.status === 409 || error.status === 422) {
            pendingClose = null;
            saveCloseRetry(null);
            confirmClose.hidden = true;
            closeStatus.textContent = error.message;
        } else {
            showCloseRetry();
        }
    } finally {
        previewClose.disabled = ticketInput.disabled = confirmClose.disabled = false;
    }
});
