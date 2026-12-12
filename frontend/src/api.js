// All backend calls go through /api (proxied to FastAPI by Vite in dev).
// VITE_API_BASE_URL is set at Docker build time (frontend/Dockerfile).
const API_BASE =
  import.meta.env.VITE_API_BASE_URL || import.meta.env.VITE_API_BASE || "/api";

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new Error("Can't reach the backend. Is the FastAPI server running?");
  }

  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map((d) => d.msg).join("; ")
      : detail || `Request failed (HTTP ${response.status})`;
    throw new Error(message);
  }
  return body;
}

export const getHealth = () => request("/health");
export const getSchema = () => request("/schema");
// clarification: { question, answer } when answering the agent's clarifying question
export const askQuestion = (question, clarification = null) =>
  request("/query", {
    method: "POST",
    body: JSON.stringify(clarification ? { question, clarification } : { question }),
  });

/**
 * Streaming version of askQuestion, using POST /query/stream (Server-Sent Events).
 *
 * The browser's EventSource only supports GET, so we read the response body
 * ourselves. The server sends blocks like:
 *
 *     event: token
 *     data: {"text": "Laptop"}
 *     <blank line>
 *
 * onEvent(event, data) is called for each block: "progress", "result",
 * "token", then "done" (the full final response). Resolves with the "done" data.
 */
export async function askQuestionStream(question, clarification, { onEvent, signal } = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}/query/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(clarification ? { question, clarification } : { question }),
      signal,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Error("Can't reach the backend. Is the FastAPI server running?");
  }

  if (!response.ok) {
    // validation errors (422) etc. come back as normal JSON, not a stream
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    throw new Error(
      Array.isArray(detail)
        ? detail.map((d) => d.msg).join("; ")
        : detail || `Request failed (HTTP ${response.status})`
    );
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let done = null;

  for (;;) {
    const { value, done: finished } = await reader.read();
    if (finished) break;
    // network chunks can split an event in half: keep the incomplete tail in `buffer`
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop();

    for (const block of blocks) {
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      const parsed = JSON.parse(data);
      onEvent?.(event, parsed);
      if (event === "done") done = parsed;
    }
  }

  if (!done) throw new Error("The connection closed before the answer finished.");
  return done;
}
