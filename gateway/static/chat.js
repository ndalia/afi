"use strict";

const consoleChat = { token: null, ready: false, busy: false, generation: 0, statusRequest: 0, lastQuestion: null };
const chatQuestionPlaceholder = $("chat-question").placeholder;

function chatControls() {
  $("chat-send").disabled = !consoleChat.ready || consoleChat.busy;
  $("chat-repeat").disabled = !consoleChat.ready || consoleChat.busy || !consoleChat.lastQuestion;
  $("chat-question").disabled = !consoleChat.ready || consoleChat.busy;
  $("chat-clear").disabled = !consoleChat.ready || consoleChat.busy;
  $("chat-question").placeholder = consoleChat.ready ? chatQuestionPlaceholder : "Chat is unavailable. Check the local agent status above.";
}

function chatSession() {
  const token = state.session?.operator.token || null;
  if (token !== consoleChat.token) {
    consoleChat.token = token;
    consoleChat.ready = false;
    consoleChat.busy = false;
    consoleChat.lastQuestion = null;
    consoleChat.generation += 1;
    $("chat-transcript").replaceChildren();
    $("chat-source").replaceChildren();
    $("chat-question").value = "";
    chatControls();
  }
  return token;
}

function chatLink(value, label) {
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) throw new Error("Unsupported citation URL");
    const link = element("a", "text-link", label || value);
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return element("span", "", label || value || "Published source");
  }
}

async function loadChatStatus() {
  const token = chatSession();
  if (!token || window.location.hash !== "#chat") return;
  const request = ++consoleChat.statusRequest;
  try {
    const result = await api("/v1/console-chat/status");
    if (token !== state.session?.operator.token || request !== consoleChat.statusRequest) return;
    consoleChat.ready = Boolean(result.enabled && result.ready);
    $("chat-status").textContent = result.message;
    $("chat-status").classList.toggle("environment-notice", result.enabled === false);
    $("chat-status").classList.toggle("error", result.enabled !== false && !consoleChat.ready);
    $("chat-source").replaceChildren();
    if (result.source_url) $("chat-source").append(document.createTextNode("Published source: "), chatLink(result.source_url));
  } catch (error) {
    if (token !== state.session?.operator.token || request !== consoleChat.statusRequest) return;
    consoleChat.ready = false;
    $("chat-status").textContent = error.message;
    $("chat-status").classList.remove("environment-notice");
    $("chat-status").classList.add("error");
  }
  chatControls();
}

function chatMilliseconds(value) { return Number.isFinite(value) ? `${Math.round(value)} ms` : "Time not reported"; }

function appendChatQuestion(question) {
  const turn = element("section", "chat-turn");
  const request = element("div", "chat-question-bubble");
  request.append(element("h2", "", "You"), element("p", "chat-text", question));
  const answer = element("article", "chat-answer");
  answer.append(element("h2", "", "Stripe agent"), element("p", "chat-text", "Retrieving evidence through MCP and preparing an answer…"));
  turn.append(request, answer);
  $("chat-transcript").append(turn);
  return answer;
}

function renderChatAnswer(target, result) {
  target.replaceChildren(element("h2", "", "Stripe agent"), element("p", "chat-text", result.answer));
  const info = element("p", "chat-response-info", `${result.status} · ${result.model === "codex" ? "Codex answer" : "Evidence response; no model answer"} · ${chatMilliseconds(result.duration_ms)}`);
  target.append(info);
  const citations = element("section", "chat-citations");
  citations.append(element("h3", "", "Sources"));
  if (!result.citations.length) citations.append(element("p", "field-hint", "No source citation was returned for this answer."));
  for (const citation of result.citations) {
    const source = element("div", "chat-citation");
    source.append(chatLink(citation.url, citation.title || citation.url || citation.document_name), element("p", "chat-citation-url", citation.url || citation.document_name || "Document source"), element("p", "field-hint", `${citation.freshness} · Revision ${citation.revision_number} · Retrieved ${readableDate(citation.retrieved_at)} · Expires ${readableDate(citation.expires_at)}`));
    citations.append(source);
  }
  target.append(citations);
  const trace = element("section", "chat-tool-trace");
  trace.append(element("h3", "", `MCP tool calls (${result.tool_calls.length})`));
  for (const call of result.tool_calls) {
    const details = element("details", "chat-tool-call");
    const cache = ["hit", "miss"].includes(call.cache_status) ? call.cache_status : "not reported";
    details.append(element("summary", "", `${call.tool} · Knowledge cache: ${cache} · ${chatMilliseconds(call.duration_ms)}`));
    details.append(element("p", "field-hint", `Tool result: ${call.status}`), element("pre", "json-output", json(call.arguments)));
    trace.append(details);
  }
  if (!result.tool_calls.length) trace.append(element("p", "field-hint", "No MCP call was reported."));
  target.append(trace);
}

async function sendChatQuestion(question) {
  const token = chatSession();
  if (!token || !consoleChat.ready || consoleChat.busy || !question) return;
  const generation = consoleChat.generation;
  consoleChat.busy = true;
  consoleChat.lastQuestion = question;
  chatControls();
  const target = appendChatQuestion(question);
  $("chat-status").textContent = "Retrieving through MCP, then answering from cited evidence…";
  $("chat-status").classList.remove("error");
  try {
    const result = await api("/v1/console-chat/messages", { method: "POST", body: { question } });
    if (generation !== consoleChat.generation || token !== state.session?.operator.token) return;
    renderChatAnswer(target, result);
    $("chat-question").value = "";
    $("chat-status").textContent = "Answer complete. Inspect the citations and recorded MCP call below.";
    target.scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (generation !== consoleChat.generation || token !== state.session?.operator.token) return;
    target.replaceChildren(element("h2", "", "Could not complete this answer"), element("p", "chat-text error", error.message));
    $("chat-status").textContent = error.message;
    $("chat-status").classList.add("error");
  } finally {
    if (generation === consoleChat.generation && token === state.session?.operator.token) {
      consoleChat.busy = false;
      chatControls();
    }
  }
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("chat-question").reportValidity()) return;
  sendChatQuestion($("chat-question").value.trim());
});
$("chat-repeat").addEventListener("click", () => sendChatQuestion(consoleChat.lastQuestion));
$("chat-clear").addEventListener("click", () => {
  if (consoleChat.busy) return;
  consoleChat.generation += 1;
  consoleChat.lastQuestion = null;
  $("chat-transcript").replaceChildren();
  $("chat-question").value = "";
  loadChatStatus();
  chatControls();
  $("chat-question").focus();
});
window.addEventListener("hashchange", loadChatStatus);
window.addEventListener("afi-session-change", loadChatStatus);
chatControls();
loadChatStatus();
