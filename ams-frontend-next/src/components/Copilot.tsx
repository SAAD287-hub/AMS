"use client";

import dynamic from "next/dynamic";
import { FormEvent, KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";

import { friendlyMessage } from "@/lib/api";
import {
  type AssistantThreadMessage,
  buildAssistantHistory,
  streamAssistantResponse,
} from "@/lib/assistant";

// The OpenUI renderer pulls in @openuidev/* (~1.7MB) and only a minority of
// answers use it, so it loads on first need rather than with the panel.
const AssistantOpenUiRenderer = dynamic(
  () => import("@/components/AssistantOpenUiRenderer").then(m => ({ default: m.AssistantOpenUiRenderer })),
  { ssr: false, loading: () => <p className="copilot-note">Rendering…</p> },
);

const SUGGESTIONS = [
  "Which items are below their stock threshold?",
  "Show inspections still waiting on the central register",
  "What was moved into CSIT Department this month?",
];

const WELCOME: AssistantThreadMessage = {
  id: "welcome",
  role: "assistant",
  kind: "text",
  text: "Ask about stock, locations, entries, inspections, maintenance or depreciation.",
};

function newId(prefix: string) {
  return `${prefix}-${globalThis.crypto?.randomUUID?.() ?? Date.now().toString(36)}`;
}

export function Copilot() {
  const [isOpen, setIsOpen] = useState(false);
  const [messages, setMessages] = useState<AssistantThreadMessage[]>([WELCOME]);
  const [input, setInput] = useState("");
  const [isSending, setIsSending] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const threadRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    threadRef.current?.scrollTo({ top: threadRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, status, isOpen]);

  useEffect(() => {
    if (isOpen) inputRef.current?.focus();
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setIsOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen]);

  const send = useCallback(async (text: string) => {
    const question = text.trim();
    if (!question || isSending) return;

    const history = buildAssistantHistory(messages);
    const replyId = newId("assistant");

    setMessages(prev => [...prev, { id: newId("user"), role: "user", kind: "text", text: question }]);
    setInput("");
    setError(null);
    setIsSending(true);
    setStatus("Querying the AMS database");

    let streamed = "";
    try {
      await streamAssistantResponse({
        message: question,
        history,
        onEvent: event => {
          if (event.type === "status") {
            setStatus(event.message);
            return;
          }
          if (event.type === "sql_answer") {
            setStatus("Preparing the answer");
            return;
          }
          if (event.type === "openui_delta") {
            streamed += event.delta;
            return;
          }
          if (event.type === "final") {
            const isOpenUi = event.mode === "openui" && Boolean(event.openui_code);
            setMessages(prev => [...prev, {
              id: replyId,
              role: "assistant",
              kind: isOpenUi ? "openui" : "text",
              text: isOpenUi ? "" : event.text,
              openuiCode: isOpenUi ? event.openui_code ?? streamed : undefined,
              sqlAnswer: event.sql_answer,
            }]);
            return;
          }
          if (event.type === "error") {
            throw new Error(event.message);
          }
        },
      });
    } catch (err) {
      setError(friendlyMessage(err instanceof Error ? err.message : "The assistant could not answer."));
    } finally {
      setIsSending(false);
      setStatus(null);
    }
  }, [isSending, messages]);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void send(input);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void send(input);
    }
  }

  return (
    <>
      <button
        type="button"
        className="copilot-launcher"
        aria-label={isOpen ? "Close assistant" : "Open assistant"}
        aria-expanded={isOpen}
        onClick={() => setIsOpen(open => !open)}
      >
        {/* Filled sparkle: the icon convention for an AI action, and it reads
            at 20px where a stroked chat bubble turns to mush. */}
        <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path d="M12 2.5c.3 0 .56.2.64.49l.9 3.2a4.8 4.8 0 0 0 3.32 3.32l3.2.9a.67.67 0 0 1 0 1.28l-3.2.9a4.8 4.8 0 0 0-3.32 3.32l-.9 3.2a.67.67 0 0 1-1.28 0l-.9-3.2a4.8 4.8 0 0 0-3.32-3.32l-3.2-.9a.67.67 0 0 1 0-1.28l3.2-.9a4.8 4.8 0 0 0 3.32-3.32l.9-3.2a.67.67 0 0 1 .64-.49Z" />
          <path d="M18.6 2.5c.15 0 .28.1.32.24l.36 1.26c.13.45.48.8.93.93l1.26.36a.33.33 0 0 1 0 .64l-1.26.36c-.45.13-.8.48-.93.93l-.36 1.26a.33.33 0 0 1-.64 0l-.36-1.26a1.33 1.33 0 0 0-.93-.93l-1.26-.36a.33.33 0 0 1 0-.64l1.26-.36c.45-.13.8-.48.93-.93l.36-1.26a.33.33 0 0 1 .32-.24Z" opacity="0.65" />
        </svg>
        <span className="copilot-launcher-label">Assistant</span>
      </button>

      {isOpen ? (
        <aside className="copilot-panel" role="dialog" aria-label="AMS assistant">
          <header className="copilot-head">
            <div>
              <strong>Assistant</strong>
              <span className="copilot-head-sub">Reads live AMS data within your permissions</span>
            </div>
            <button type="button" className="copilot-close" onClick={() => setIsOpen(false)} aria-label="Close">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          </header>

          <div className="copilot-thread" ref={threadRef}>
            {messages.map(message => (
              <div key={message.id} className={`copilot-msg copilot-msg--${message.role}`}>
                {message.kind === "openui" && message.openuiCode ? (
                  <AssistantOpenUiRenderer code={message.openuiCode} isStreaming={false} />
                ) : (
                  <p>{message.text}</p>
                )}
                {message.sqlAnswer && message.kind === "openui" ? (
                  <p className="copilot-note">{message.sqlAnswer}</p>
                ) : null}
              </div>
            ))}

            {status ? (
              <div className="copilot-msg copilot-msg--assistant">
                <p className="copilot-status"><i /><i /><i />{status}</p>
              </div>
            ) : null}

            {error ? (
              <div className="copilot-error" role="alert">
                <p>{error}</p>
                <button type="button" onClick={() => setError(null)}>Dismiss</button>
              </div>
            ) : null}

            {/* Shown whenever the assistant is idle and has nothing in flight,
                not only on the very first turn — after an error or a short
                answer the thread would otherwise be a dead end. */}
            {!isSending && !status ? (
              <div className="copilot-suggestions">
                {SUGGESTIONS.map(suggestion => (
                  <button key={suggestion} type="button" onClick={() => void send(suggestion)}>
                    {suggestion}
                  </button>
                ))}
              </div>
            ) : null}
          </div>

          <form className="copilot-compose" onSubmit={onSubmit}>
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              placeholder="Ask about stock, locations, inspections…"
              onChange={event => setInput(event.target.value)}
              onKeyDown={onKeyDown}
              disabled={isSending}
            />
            <button type="submit" disabled={!input.trim() || isSending} aria-label="Send">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                <path d="m5 12 14-7-4.5 7L19 19 5 12Z" />
              </svg>
            </button>
          </form>
        </aside>
      ) : null}
    </>
  );
}
