import type { AppState, ChatResponse, Meta } from "../types";
import { createInstantBackend } from "./instantDemo";
import { loadSettings } from "./settings";

export interface ToolResult {
  result?: Record<string, unknown>;
  error?: string;
  state?: AppState;
}

export interface Backend {
  start(onProgress: (text: string) => void): Promise<{ state: AppState; meta: Meta; products: number }>;
  chat(message: string): Promise<ChatResponse>;
  tool(name: string, args: Record<string, unknown>): Promise<ToolResult>;
  confirm(token: string): Promise<ToolResult>;
  reset(): Promise<{ state: AppState }>;
}

function createPyodideBackend(): Backend {
  const worker = new Worker(new URL("./pyWorker.ts", import.meta.url), { type: "module" });
  const pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>();
  let nextId = 1;
  let onProgress: (text: string) => void = () => {};

  worker.onmessage = (event: MessageEvent) => {
    const msg = event.data;
    if (msg.type === "progress") return onProgress(msg.text);
    const p = pending.get(msg.id);
    if (!p) return;
    pending.delete(msg.id);
    if (msg.error) p.reject(new Error(msg.error));
    else p.resolve(msg.result);
  };

  const call = <T,>(method: string, ...args: unknown[]) =>
    new Promise<T>((resolve, reject) => {
      const id = nextId++;
      pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
      worker.postMessage({ id, method, args });
    });

  return {
    start(progress) {
      onProgress = progress;
      return call("init");
    },
    async chat(message) {
      const res = await call<ChatResponse>("chat", message, loadSettings());
      if (res.error) throw new Error(res.error);
      return res;
    },
    tool: (name, args) => call("tool", name, args),
    confirm: (token) => call("confirm", token),
    reset: () => call("reset"),
  };
}

// The full agent runs the real Python package in the browser with Pyodide, which
// means downloading the runtime on first visit. That download can fail — a slow
// network, a blocked CDN, or a bad module fetch ("Failed to fetch dynamically
// imported module … pyodide.mjs") used to leave visitors on a dead error screen.
// Now the page falls back to the instant demo instead: a deterministic agent over
// 35 real products with the same tools, basket, orders and guardrails, clearly
// labelled in the UI. Nothing is ever half-loaded with no way forward.
const PYODIDE_TIMEOUT_MS = 20000;

function withTimeout<T>(promise: Promise<T>, ms: number, label: string): Promise<T> {
  return Promise.race([
    promise,
    new Promise<T>((_resolve, reject) => setTimeout(() => reject(new Error(label)), ms)),
  ]);
}

export function createBackend(): Backend {
  const pyodide = createPyodideBackend();
  const instant = createInstantBackend();
  let active: Backend = pyodide;

  return {
    async start(progress) {
      try {
        const s = await withTimeout(
          pyodide.start(progress),
          PYODIDE_TIMEOUT_MS,
          "The full Python agent took too long to start.",
        );
        active = pyodide;
        return { ...s, meta: { ...s.meta, mode: "pyodide" } };
      } catch {
        progress("Starting the instant demo instead");
        const s = await instant.start(progress);
        active = instant;
        return { ...s, meta: { ...s.meta, mode: "instant" } };
      }
    },
    chat: (message) => active.chat(message),
    tool: (name, args) => active.tool(name, args),
    confirm: (token) => active.confirm(token),
    reset: () => active.reset(),
  };
}
