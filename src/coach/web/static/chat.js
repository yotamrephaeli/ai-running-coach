"use strict";

(() => {
  const log = document.getElementById("chat-log");
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const button = form.querySelector("button");

  // Same patterns as coach.web.bidi: readable numbers, no stray bold markers.
  const NUMBERS = /\d+(?:[:.,/-]\d+)*/g;
  const BOLD = /\*\*([\s\S]+?)\*\*/g;
  const isolate = (text) => text.replace(BOLD, "$1").replace(NUMBERS, "⁦$&⁩");

  const addBubble = (role, text) => {
    const bubble = document.createElement("div");
    bubble.className = `bubble bubble-${role}`;
    bubble.dir = "auto";
    bubble.textContent = text;
    log.appendChild(bubble);
    bubble.scrollIntoView({ block: "end" });
    return bubble;
  };

  const handleEvent = (event, state) => {
    if (event.kind === "text") {
      state.text += event.text;
      state.bubble.textContent = isolate(state.text);
      state.bubble.scrollIntoView({ block: "end" });
    } else if (event.kind === "notice") {
      log.insertBefore(makeNotice(event.text), state.bubble);
    } else if (event.kind === "error") {
      state.bubble.textContent = event.text;
      state.bubble.classList.add("bubble-error");
      state.failed = true;
    }
  };

  const makeNotice = (text) => {
    const notice = document.createElement("div");
    notice.className = "alert alert-warning";
    notice.dir = "auto";
    notice.textContent = text;
    return notice;
  };

  const send = async (text) => {
    const state = { text: "", bubble: addBubble("assistant", log.dataset.thinking), failed: false };
    const body = new FormData(form);
    body.set("text", text);
    const response = await fetch(form.action, {
      method: "POST",
      body,
      headers: { "X-CSRF-Token": body.get("csrf_token") },
    });
    if (!response.ok || !response.body) {
      throw new Error(`status ${response.status}`);
    }
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const part of parts) {
        if (part.startsWith("data: ")) {
          handleEvent(JSON.parse(part.slice(6)), state);
        }
      }
    }
    if (!state.text && !state.failed) {
      state.bubble.textContent = log.dataset.error;
    }
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    addBubble("user", isolate(text));
    input.value = "";
    button.disabled = true;
    try {
      await send(text);
    } catch {
      addBubble("assistant", log.dataset.error).classList.add("bubble-error");
    } finally {
      button.disabled = false;
      input.focus();
    }
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  log.lastElementChild?.scrollIntoView({ block: "end" });
})();
