// The web inbox. Everything a message says is put on the page as text
// (textContent), never as markup; an HTML body is shown only in a sandboxed
// frame the server also serves with a sandbox policy.
"use strict";

const REFRESH_MS = 4000;
const $ = (id) => document.getElementById(id);

const state = {
  mailbox: null, // null = all mail
  query: "",
  selected: null, // id of the open message
  domain: "",
  smtpPort: 0,
  sender: "",
};

async function api(path, options = {}) {
  const init = { method: options.method || "GET", headers: {} };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, init);
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null; // an empty or non-JSON body: the status below still decides
  }
  if (!response.ok) {
    const detail = data && data.detail;
    const message = typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : response.statusText;
    throw new Error(message || `Request failed (${response.status})`);
  }
  return data;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function when(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const sameDay = date.toDateString() === new Date().toDateString();
  return sameDay
    ? date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : date.toLocaleDateString([], { month: "short", day: "numeric" });
}

function setStatus(text) {
  $("status").textContent = text;
}

async function loadStatus() {
  const health = await api("/healthz");
  state.domain = health.domain;
  state.smtpPort = health.smtp_port;
  state.sender = state.sender || `me@${health.domain}`;
  const count = health.messages === 1 ? "1 message" : `${health.messages} messages`;
  setStatus(`${count} stored · SMTP on port ${health.smtp_port} · domain ${health.domain} · nothing is relayed`);
}

async function loadMailboxes() {
  const { mailboxes } = await api("/api/mailboxes");
  const list = $("mailboxes");
  const total = mailboxes.reduce((sum, box) => sum + box.total, 0);
  const unread = mailboxes.reduce((sum, box) => sum + box.unread, 0);
  const rows = [{ address: null, label: "All mail", total, unread }].concat(
    mailboxes.map((box) => ({ address: box.address, label: box.address, total: box.total, unread: box.unread })),
  );
  list.replaceChildren(
    ...rows.map((row) => {
      const button = el("button");
      button.type = "button";
      button.append(el("span", "address", row.label));
      button.append(el("span", "count", row.unread ? `${row.unread} unread of ${row.total}` : String(row.total)));
      if (row.address === state.mailbox) button.setAttribute("aria-current", "true");
      button.addEventListener("click", () => {
        state.mailbox = row.address;
        refresh();
      });
      const item = el("li");
      item.append(button);
      return item;
    }),
  );
}

async function loadMessages() {
  const params = new URLSearchParams({ limit: "100" });
  if (state.mailbox) params.set("mailbox", state.mailbox);
  if (state.query) params.set("q", state.query);
  const { messages, total } = await api(`/api/messages?${params}`);
  $("list-title").textContent = state.mailbox || "All mail";
  const list = $("messages");
  list.replaceChildren(
    ...messages.map((message) => {
      const button = el("button", message.read ? "" : "unread");
      button.type = "button";
      const line = el("span", "line");
      line.append(el("span", "from", message.from || "(no sender)"), el("span", "when", when(message.received_at)));
      button.append(line, el("div", "subject", message.subject || "(no subject)"), el("div", "preview", message.preview));
      // In "All mail" the same message appears once per recipient: say whose copy this is.
      if (!state.mailbox) button.append(el("div", "box", `in ${message.mailbox}`));
      if (message.id === state.selected) button.setAttribute("aria-current", "true");
      button.addEventListener("click", () => openMessage(message.id));
      const item = el("li");
      item.append(button);
      return item;
    }),
  );
  const empty = $("list-empty");
  empty.hidden = messages.length > 0;
  if (!messages.length) {
    empty.textContent = state.query
      ? "No message matches that search."
      : `No mail yet. Send some over SMTP (port ${state.smtpPort} in the container), or use Compose: any address works, such as anyone@${state.domain}.`;
  } else if (total > messages.length) {
    empty.hidden = false;
    empty.textContent = `Showing the newest ${messages.length} of ${total}.`;
  }
}

function closeMessage() {
  state.selected = null;
  $("reader-body").hidden = true;
  $("reader-empty").hidden = false;
  $("m-frame").hidden = true;
  $("m-frame").removeAttribute("src");
}

async function openMessage(id) {
  let message;
  try {
    message = await api(`/api/messages/${id}?mark_read=true`);
  } catch (error) {
    closeMessage();
    setStatus(error.message);
    return;
  }
  state.selected = id;
  $("reader-empty").hidden = true;
  $("reader-body").hidden = false;
  $("m-subject").textContent = message.subject || "(no subject)";
  $("m-from").textContent = message.from;
  $("m-to").textContent = message.to || "(undisclosed recipients)";
  $("m-cc").textContent = message.cc;
  document.querySelectorAll(".cc-row").forEach((node) => {
    node.hidden = !message.cc;
  });
  $("m-mailbox").textContent = message.mailbox;
  $("m-received").textContent = new Date(message.received_at).toLocaleString();
  $("m-text").textContent = message.text || "(no text)";
  $("m-raw").href = `/api/messages/${id}/raw`;

  const frame = $("m-frame");
  const toggle = $("m-html");
  frame.hidden = true;
  frame.removeAttribute("src");
  $("m-text").hidden = false;
  toggle.hidden = !message.has_html;
  toggle.textContent = "Show HTML";
  toggle.onclick = () => {
    const showing = !frame.hidden;
    frame.hidden = showing;
    $("m-text").hidden = !showing;
    toggle.textContent = showing ? "Show HTML" : "Show text";
    if (!showing) frame.src = `/api/messages/${id}/html`;
  };

  $("m-attachments").replaceChildren(
    ...message.attachments.map((attachment) => {
      const link = el("a", "", `${attachment.filename} (${attachment.content_type}, ${attachment.size} bytes)`);
      link.href = `/api/messages/${id}/attachments/${attachment.index}`;
      link.setAttribute("download", "");
      const item = el("li");
      item.append(link);
      return item;
    }),
  );

  $("m-reply").onclick = () => openCompose({ replyTo: message });
  $("m-unread").onclick = async () => {
    await api(`/api/messages/${id}/read`, { method: "POST", body: { read: false } });
    closeMessage();
    refresh();
  };
  $("m-delete").onclick = async () => {
    if (!window.confirm("Delete this message? This cannot be undone.")) return;
    await api(`/api/messages/${id}`, { method: "DELETE" });
    closeMessage();
    refresh();
  };
  refresh();
}

let replyingTo = null;

function openCompose({ replyTo } = {}) {
  replyingTo = replyTo || null;
  $("c-error").hidden = true;
  $("compose-title").textContent = replyTo ? "Reply" : "New message";
  $("c-from").value = replyTo ? replyTo.mailbox : state.mailbox || state.sender;
  $("c-to").value = replyTo ? replyTo.reply_to || replyTo.from : "";
  $("c-subject").value = replyTo ? (/^re:/i.test(replyTo.subject) ? replyTo.subject : `Re: ${replyTo.subject}`) : "";
  $("c-text").value = "";
  // A reply keeps the thread, so its addresses and subject are the server's to set.
  for (const id of ["c-from", "c-to", "c-subject"]) $(id).readOnly = Boolean(replyTo);
  $("compose").showModal();
  (replyTo ? $("c-text") : $("c-to")).focus();
}

async function sendCompose(event) {
  event.preventDefault();
  const error = $("c-error");
  error.hidden = true;
  $("compose-send").disabled = true;
  try {
    if (replyingTo) {
      await api(`/api/messages/${replyingTo.id}/reply`, { method: "POST", body: { text: $("c-text").value } });
    } else {
      state.sender = $("c-from").value.trim();
      await api("/api/messages", {
        method: "POST",
        body: {
          from: state.sender,
          to: $("c-to").value.split(",").map((value) => value.trim()).filter(Boolean),
          subject: $("c-subject").value,
          text: $("c-text").value,
        },
      });
    }
    $("compose").close();
    refresh();
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    $("compose-send").disabled = false;
  }
}

let refreshing = false;

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    await Promise.all([loadStatus(), loadMailboxes(), loadMessages()]);
  } catch (error) {
    setStatus(`Cannot reach the server: ${error.message}`);
  } finally {
    refreshing = false;
  }
}

$("compose-open").addEventListener("click", () => openCompose());
$("compose-cancel").addEventListener("click", () => $("compose").close());
$("compose-form").addEventListener("submit", sendCompose);
let searchTimer = null;
$("search").addEventListener("input", (event) => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    state.query = event.target.value.trim();
    refresh();
  }, 200);
});

refresh();
window.setInterval(() => {
  if (!document.hidden) refresh();
}, REFRESH_MS);
