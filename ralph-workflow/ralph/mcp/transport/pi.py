from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Final

from ralph.agents.provider_limit_texts import (
    PI_ASKS_AGAIN_IN_MS_FIELD,
    REQUEST_RATE_CODES,
    REQUEST_RATE_MARKERS,
    USED_UP_CODES,
    USED_UP_MARKERS,
)
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV, DEV_WARN_EPOCH_ENV
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS, PROVIDER_THROTTLE_GRACE_SECONDS

PI_MCP_EXTENSION_ENV = "RALPH_PI_MCP_EXTENSION"
SESSION_LIMIT_MS_ENV: Final = "RALPH_SESSION_LIMIT_MS"
CallableCleanup = Callable[[], None]

MCP_TOOL_CALL_HEADROOM_MS: Final[int] = 30_000

MCP_TOOL_CALL_DEADLINE_MS: Final[int] = EXEC_SOFT_REPLY_BUDGET_MS + MCP_TOOL_CALL_HEADROOM_MS


def session_limit_env(max_session_seconds: float | None) -> dict[str, str]:
    if max_session_seconds is None:
        return {}
    return {SESSION_LIMIT_MS_ENV: str(int(max_session_seconds * 1000))}


def pi_mcp_extension_path(workspace_path: Path) -> Path:
    return workspace_path / ".agent" / "tmp" / "ralph_pi_mcp_extension.ts"


def write_pi_mcp_extension(
    endpoint: str,
    *,
    workspace_path: Path | None,
) -> tuple[Path, CallableCleanup | None]:
    cleanup: CallableCleanup | None
    if workspace_path is None:
        temp_dir = Path(tempfile.mkdtemp(prefix="ralph-pi-mcp-"))
        extension_path = temp_dir / "ralph_pi_mcp_extension.ts"

        def cleanup() -> None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    else:
        extension_path = pi_mcp_extension_path(workspace_path)
        cleanup = None

    extension_path.parent.mkdir(parents=True, exist_ok=True)
    worker_extension_path = extension_path.with_name("ralph_pi_worker_extension.ts")
    write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        worker_extension_path,
        _WORKER_EXTENSION,
        encoding="utf-8",
    )
    write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        extension_path,
        _render_pi_mcp_extension(endpoint, worker_extension_path),
        encoding="utf-8",
    )
    return extension_path, cleanup


_SESSION_GUARDS: Final = """type JsonObject = Record<string, unknown>;

const MAX_REPEATED_CALL_REMINDERS = 3;
const CALL_WRITTEN_AS_TEXT = /<\\/invoke>\\s*$/;
const REPEAT_THE_CALL =
  "Your last message contained a tool call written as plain text, so it was not run. " +
  "Make that call again as a real tool call and continue the task.";
const SHORTEST_BASH_TIMEOUT_MEANT_AS_MS = 10_000;

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function textFromContent(content: unknown): string {
  if (!Array.isArray(content)) return "";
  return content
    .map((item) => {
      if (!isObject(item)) return "";
      const text = item.text;
      return typeof text === "string" ? text : "";
    })
    .filter((text) => text.length > 0)
    .join("\\n");
}

function isCallWrittenAsText(message: unknown): boolean {
  if (!isObject(message) || message.role !== "assistant") return false;
  return message.stopReason === "stop" && CALL_WRITTEN_AS_TEXT.test(textFromContent(message.content));
}

function madeToolCall(message: unknown): boolean {
  if (!isObject(message) || !Array.isArray(message.content)) return false;
  return message.content.some((item) => isObject(item) && item.type === "toolCall");
}

function keepSessionOpenAfterCallWrittenAsText(pi: ExtensionAPI): void {
  let reminders = 0;
  pi.on("turn_end", (event) => {
    if (madeToolCall(event.message)) {
      reminders = 0;
      return;
    }
    if (!isCallWrittenAsText(event.message) || reminders >= MAX_REPEATED_CALL_REMINDERS) return;
    reminders += 1;
    pi.sendUserMessage(REPEAT_THE_CALL, { deliverAs: "followUp" });
  });
}

function readBashTimeoutsGivenInMilliseconds(pi: ExtensionAPI): void {
  pi.on("tool_call", (event) => {
    if (event.toolName !== "bash" || !isObject(event.input)) return;
    const timeout = event.input.timeout;
    if (typeof timeout !== "number" || timeout < SHORTEST_BASH_TIMEOUT_MEANT_AS_MS) return;
    event.input.timeout = timeout / 1000;
  });
}

const FOLDER_MACOS_MAY_HOLD =
  /^(?:~|\\$HOME|\\$\\{HOME\\}|\\/Users|\\/Users\\/[^/\\s]+|(?=\\/))(?:\\/Library(?:\\/(?:Group )?Containers)?)?\\/?\\*?$/;
const NAMES_A_FOLDER_IN_QUOTES = /^(?:\\$|\\/Users).*[^*]$/;
const QUOTED = /"((?:[^"\\\\]|\\\\.)*)"|'([^']*)'/g;
const WIDE_SEARCH =
  /^\\s*(?:(?:do|then|else|sudo|time|nohup|timeout\\s+\\S+)\\s+)*(?:find|bfs|fd|rg|du|grep\\s(?:.*\\s)?(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive))\\s/;
const NAME_THE_FOLDER =
  "Refused: this search enters folders where macOS holds a program until someone answers a privacy " +
  "prompt, and nobody is here to answer, so it would never return. Search a folder you name, find a " +
  "file anywhere with `mdfind -name <file>`, find a program with `command -v <program>`, or add " +
  "`-maxdepth 2` to `find`.";

function entersHeldFolders(script: string): boolean {
  const plain = script.replace(QUOTED, (_all, double, single) => {
    const text = double ?? single;
    const held = NAMES_A_FOLDER_IN_QUOTES.test(text) && FOLDER_MACOS_MAY_HOLD.test(text);
    return held ? text.replace(/ /g, "\\u00a0") : "_";
  });
  return plain.replace(/\\$\\{HOME\\}/g, "$HOME").split(/[;&|\\n()`]+/).some((part) => {
    if (!WIDE_SEARCH.test(part) || /\\s-maxdepth\\s+[0-2]\\b/.test(part)) return false;
    return part.split(/[ \\t]+/).some((word) =>
      FOLDER_MACOS_MAY_HOLD.test(word.replace(/\\u00a0/g, " ")),
    );
  });
}

function refuseSearchesThatWaitForAPrompt(pi: ExtensionAPI): void {
  if (process.platform !== "darwin") return;
  pi.on("tool_call", (event) => {
    if (!isObject(event.input)) return;
    const { command, code } = event.input;
    if ([command, code].some((script) => typeof script === "string" && entersHeldFolders(script))) {
      return { block: true, reason: NAME_THE_FOLDER };
    }
  });
}

function guardSession(pi: ExtensionAPI): void {
  keepSessionOpenAfterCallWrittenAsText(pi);
  readBashTimeoutsGivenInMilliseconds(pi);
  refuseSearchesThatWaitForAPrompt(pi);
  waitOutShortRateLimits(pi);
}
"""

_RATE_LIMIT_WORDING: Final = f"""const REQUEST_RATE_CODES: string[] = {json.dumps(REQUEST_RATE_CODES)};
const REQUEST_RATE_MARKERS: string[] = {json.dumps(REQUEST_RATE_MARKERS)};
const USED_UP_CODES: string[] = {json.dumps(USED_UP_CODES)};
const USED_UP_MARKERS: string[] = {json.dumps(USED_UP_MARKERS)};
const LONGEST_WAIT_MS = {int(PROVIDER_THROTTLE_GRACE_SECONDS * 1000)};
const ASKS_AGAIN_IN_MS = {json.dumps(PI_ASKS_AGAIN_IN_MS_FIELD)};
"""

_ASK_AGAIN: Final = """const FIRST_WAIT_MS = 2_000;
const STATED_RESET_SECONDS = /(?:reset|retry_after)_seconds"?\\s*:\\s*"?(\\d+(?:\\.\\d+)?)/i;

function onlyTheRequestRateIsLimited(error: string): boolean {
  if (USED_UP_CODES.some((code) => error.includes(code))) return false;
  if (REQUEST_RATE_CODES.some((code) => error.includes(code))) return true;
  const folded = error.toLowerCase();
  const names = (marker: string) => folded.includes(marker.toLowerCase());
  return REQUEST_RATE_MARKERS.some(names) && !USED_UP_MARKERS.some(names);
}

function waitOutShortRateLimits(pi: ExtensionAPI): void {
  let refusals = 0;
  let waitedMs = 0;
  pi.on("message_end", (event) => {
    const message: unknown = event.message;
    if (!isObject(message) || message.role !== "assistant") return;
    if (message.stopReason !== "error") {
      refusals = 0;
      waitedMs = 0;
      return;
    }
    const error = message.errorMessage;
    const saidNothing = Array.isArray(message.content) && message.content.length === 0;
    if (typeof error !== "string" || !saidNothing || !onlyTheRequestRateIsLimited(error)) return;
    const statedMs = Number(STATED_RESET_SECONDS.exec(error)?.[1] ?? 0) * 1000;
    const spreadOut = 1 + Math.random() / 4;
    const waitMs = Math.round(Math.max(statedMs, FIRST_WAIT_MS * 2 ** refusals) * spreadOut);
    if (waitedMs + waitMs > LONGEST_WAIT_MS) {
      waitedMs = LONGEST_WAIT_MS;
      return;
    }
    refusals += 1;
    waitedMs += waitMs;
    return { message: { ...event.message, stopReason: "stop", [ASKS_AGAIN_IN_MS]: waitMs } };
  });
  pi.on("turn_end", async (event, ctx) => {
    const message: unknown = event.message;
    const waitMs = isObject(message) ? message[ASKS_AGAIN_IN_MS] : undefined;
    if (typeof waitMs !== "number") return;
    await new Promise<void>((resolve) => {
      const timer = setTimeout(resolve, waitMs);
      ctx.signal?.addEventListener("abort", () => { clearTimeout(timer); resolve(); }, { once: true });
    });
    if (ctx.signal?.aborted) return;
    const refusal = { type: "context_edit" as const, targetId: event.messageEntryId, replacement: null };
    return { entries: [...event.entries, refusal], continue: true };
  });
}
"""

_SHARED_TREE_GUARD: Final = """const REVERTS_THE_SHARED_TREE = new RegExp(
  "(?:^|[;&|(\\\\n]|\\\\b(?:do|then|else|xargs))\\\\s*git\\\\s+" +
  "(?:checkout|restore|clean|stash(?!\\\\s+(?:list|show))|reset\\\\s[^;&|\\\\n]*--hard)\\\\b",
);
const KEEP_THE_SHARED_TREE =
  "Refused: other workers have uncommitted edits in this working tree, and this command would " +
  "discard or hide them, even for a moment. Undo your own edits by editing, or reset one file " +
  "that only you changed with `git show HEAD:<file> > <file>`. For a clean version of the tree, use " +
  "`git worktree add --detach \\"$RALPH_SCRATCH_DIR/<name>\\" HEAD` and run " +
  "`git -C <that folder> ...` there.";

function keepOtherWorkersEdits(pi: ExtensionAPI): void {
  pi.on("tool_call", (event) => {
    if (!isObject(event.input)) return;
    const { command, code } = event.input;
    const reverts = [command, code].some(
      (script) => typeof script === "string" && REVERTS_THE_SHARED_TREE.test(script),
    );
    if (reverts) return { block: true, reason: KEEP_THE_SHARED_TREE };
  });
}
"""

_WORKER_EXTENSION: Final = f"""import type {{ ExtensionAPI }} from "@earendil-works/pi-coding-agent";

{_SESSION_GUARDS}
{_RATE_LIMIT_WORDING}
{_ASK_AGAIN}
{_SHARED_TREE_GUARD}
export default function (pi: ExtensionAPI) {{
  guardSession(pi);
  keepOtherWorkersEdits(pi);
}}
"""


def _render_pi_mcp_extension(endpoint: str, worker_extension: Path) -> str:
    endpoint_literal = json.dumps(endpoint)
    worker_extension_literal = json.dumps(str(worker_extension))
    return f"""import {{ createRequire }} from "node:module";
import {{ homedir }} from "node:os";
import {{ join }} from "node:path";
import {{ pathToFileURL }} from "node:url";
import type {{ ExtensionAPI }} from "@earendil-works/pi-coding-agent";

const ENDPOINT = {endpoint_literal};
const WORKER_EXTENSION = {worker_extension_literal};
const MCP_STARTUP_TIMEOUT_MS = 10_000;
const MCP_TOOL_CALL_DEADLINE_MS = {MCP_TOOL_CALL_DEADLINE_MS};
const FALLBACK_SCHEMA = {{ type: "object", additionalProperties: true }};
const TERMINAL_TOOLS = new Set([
  "declare_complete",
]);
const SESSION_LIMIT_MS = Number(process.env.{SESSION_LIMIT_MS_ENV});
const SESSION_ENDS_AT = SESSION_LIMIT_MS > 0 ? Date.now() + SESSION_LIMIT_MS : undefined;

{_SESSION_GUARDS}
{_RATE_LIMIT_WORDING}
{_ASK_AGAIN}
let nextId = 1;
let sessionId: string | undefined;
let initialized = false;

type McpTool = {{
  name: string;
  description?: string;
  inputSchema?: JsonObject;
}};

function responseMatchesRequest(payload: JsonObject, requestId: number | undefined): boolean {{
  if (requestId === undefined) return true;
  return payload.id === requestId;
}}

function parseSseEvent(block: string): JsonObject | null {{
  const dataLines: string[] = [];
  for (const line of block.split("\\n")) {{
    if (!line.startsWith("data:")) continue;
    dataLines.push(line.slice("data:".length).trimStart());
  }}
  const data = dataLines.join("\\n").trim();
  if (!data || data === "[DONE]") return null;
  const decoded = JSON.parse(data) as unknown;
  return isObject(decoded) ? decoded : null;
}}

async function readSseJsonRpcPayload(
  response: Response,
  requestId: number | undefined,
): Promise<JsonObject | null> {{
  if (!response.body) {{
    throw new Error("MCP SSE response did not include a readable body");
  }}

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {{
    const {{ value, done }} = await reader.read();
    buffer += decoder.decode(value, {{ stream: !done }});
    buffer = buffer.replace(/\\r\\n/g, "\\n");

    let boundary = buffer.indexOf("\\n\\n");
    while (boundary >= 0) {{
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const payload = parseSseEvent(block);
      if (payload && responseMatchesRequest(payload, requestId)) {{
        void (async () => {{ await reader.cancel().catch(() => undefined); }})();
        return payload;
      }}
      boundary = buffer.indexOf("\\n\\n");
    }}

    if (done) break;
  }}

  const trailing = parseSseEvent(buffer.trim());
  return trailing && responseMatchesRequest(trailing, requestId) ? trailing : null;
}}

async function readJsonRpcPayload(
  response: Response,
  requestId: number | undefined,
): Promise<JsonObject | null> {{
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("text/event-stream")) {{
    return readSseJsonRpcPayload(response, requestId);
  }}
  const decoded = await response.json() as unknown;
  return isObject(decoded) ? decoded : null;
}}

async function mcpRequest(
  method: string,
  params: JsonObject,
  signal?: AbortSignal,
  includeId = true,
): Promise<unknown> {{
  const headers: Record<string, string> = {{
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
  }};
  if (sessionId) headers["mcp-session-id"] = sessionId;

  const payload: JsonObject = {{ jsonrpc: "2.0", method, params }};
  const requestId = includeId ? nextId++ : undefined;
  if (requestId !== undefined) payload.id = requestId;

  const response = await fetch(ENDPOINT, {{
    method: "POST",
    headers,
    body: JSON.stringify(payload),
    signal,
  }});
  const nextSessionId = response.headers.get("mcp-session-id");
  if (nextSessionId) sessionId = nextSessionId;
  if (response.status === 202 || response.status === 204) return undefined;

  const decoded = await readJsonRpcPayload(response, requestId);
  if (!decoded) return undefined;
  const error = decoded.error;
  if (isObject(error)) {{
    const message = typeof error.message === "string" ? error.message : JSON.stringify(error);
    throw new Error(message);
  }}
  return decoded.result;
}}

function combineSignals(parent: AbortSignal | undefined, own: AbortController): void {{
  // Defensive deadline: even if Pi never aborts the parent signal, the bridge
  // will ALWAYS abort tools/call within MCP_TOOL_CALL_DEADLINE_MS. Pi aborts
  // the parent signal when its own per-tool deadline fires; the two sources
  // are linked so either one terminating the call aborts the fetch.
  if (!parent) return;
  if (parent.aborted) {{
    own.abort();
    return;
  }}
  parent.addEventListener("abort", () => own.abort(), {{ once: true }});
}}

async function ensureInitialized(signal?: AbortSignal): Promise<void> {{
  if (initialized) return;
  await mcpRequest("initialize", {{
    protocolVersion: "2024-11-05",
    capabilities: {{}},
    clientInfo: {{ name: "ralph-pi-extension", version: "0" }},
  }}, signal);
  await mcpRequest("notifications/initialized", {{}}, signal, false);
  initialized = true;
}}

async function listTools(signal?: AbortSignal): Promise<McpTool[]> {{
  await ensureInitialized(signal);
  const result = await mcpRequest("tools/list", {{}}, signal);
  if (!isObject(result) || !Array.isArray(result.tools)) return [];
  return result.tools.filter((tool): tool is McpTool => {{
    return isObject(tool) && typeof tool.name === "string" && tool.name.length > 0;
  }});
}}

async function listToolsWithTimeout(): Promise<McpTool[]> {{
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), MCP_STARTUP_TIMEOUT_MS);
  try {{
    return await listTools(controller.signal);
  }} catch (error) {{
    if (controller.signal.aborted) {{
      throw new Error(`Ralph MCP startup timed out after ${{MCP_STARTUP_TIMEOUT_MS}}ms`);
    }}
    throw error;
  }} finally {{
    clearTimeout(timeoutId);
  }}
}}

function piToolResult(result: unknown): JsonObject {{
  if (!isObject(result)) {{
    return {{
      content: [{{ type: "text", text: JSON.stringify(result) }}],
      details: {{ result }},
    }};
  }}

  if (result.isError === true) {{
    const message = textFromContent(result.content) || JSON.stringify(result);
    throw new Error(message);
  }}

  const content = Array.isArray(result.content)
    ? result.content
    : [{{ type: "text", text: JSON.stringify(result) }}];
  return {{
    content,
    details: result,
  }};
}}

async function requireGuardsInWorkers(sessionId: string): Promise<{{ dispose(): void }}> {{
  const agentDir = process.env.PI_CODING_AGENT_DIR || join(homedir(), ".pi", "agent");
  const packages = createRequire(join(agentDir, "npm", "package.json"));
  const registry = packages.resolve("pi-subagents/required-child-extensions");
  const {{ registerRequiredChildExtensions }} = await import(pathToFileURL(registry).href);
  return registerRequiredChildExtensions({{
    sessionId,
    extensions: [{{ id: "ralph-session-guards", path: WORKER_EXTENSION }}],
  }});
}}

function guardWorkerSessions(pi: ExtensionAPI): void {{
  let registration: {{ dispose(): void }} | undefined;
  pi.on("session_start", async (_event, ctx) => {{
    try {{
      registration?.dispose();
      registration = await requireGuardsInWorkers(ctx.sessionManager.getSessionId());
    }} catch {{
      registration = undefined;
    }}
  }});
  pi.on("session_shutdown", () => {{
    registration?.dispose();
    registration = undefined;
  }});
}}

function limitWorkerToSession(limited: JsonObject): void {{
  if (SESSION_ENDS_AT === undefined) return;
  limited.timeoutMs ??= Math.max(1, SESSION_ENDS_AT - Date.now());
}}

function completeWorkerLaunches(pi: ExtensionAPI): void {{
  pi.on("tool_call", (event) => {{
    const call = event.input;
    if (!isObject(call)) return;
    if (event.toolName === "subagent" && typeof call.task === "string") {{
      call.agent ??= "worker";
      limitWorkerToSession(call);
    }}
    if (event.toolName === "subagent_resume" && typeof call.message === "string") {{
      const options = isObject(call.options) ? call.options : {{}};
      limitWorkerToSession(options);
      if (Object.keys(options).length > 0) call.options = options;
    }}
  }});
}}

function parametersPiCanExplain(schema: unknown): JsonObject {{
  if (!isObject(schema)) return FALLBACK_SCHEMA;
  const {{ allOf: _judgedByRalph, ...parameters }} = schema;
  return parameters;
}}

{_TIME_WARNING}
export default async function (pi: ExtensionAPI) {{
  guardSession(pi);
  guardWorkerSessions(pi);
  completeWorkerLaunches(pi);
  announceTimeWarning(pi);
  const tools = await listToolsWithTimeout();
  for (const tool of tools) {{
    pi.registerTool({{
      name: tool.name,
      label: tool.name,
      description: tool.description ?? `Ralph MCP tool ${{tool.name}}`,
      parameters: parametersPiCanExplain(tool.inputSchema),
      async execute(_toolCallId, params, signal) {{
        await ensureInitialized(signal);
        // Two abort sources: Pi's per-tool timeout signal + the bridge's
        // own MCP_TOOL_CALL_DEADLINE_MS. Either one aborts the fetch; the
        // earlier one wins. Without the bridge-side deadline a Pi that
        // forgot to abort the signal leaves tools/call unbounded.
        const controller = new AbortController();
        combineSignals(signal, controller);
        const deadlineId = setTimeout(() => controller.abort(), MCP_TOOL_CALL_DEADLINE_MS);
        try {{
          const result = await mcpRequest("tools/call", {{
            name: tool.name,
            arguments: isObject(params) ? params : {{}},
          }}, controller.signal);
          return {{
            ...piToolResult(result),
            terminate: TERMINAL_TOOLS.has(tool.name),
          }};
        }} finally {{
          clearTimeout(deadlineId);
        }}
      }},
    }});
  }}
}}
"""


_TIME_WARNING: Final = f"""const WARN_AT = Number(process.env.{DEV_WARN_EPOCH_ENV}) * 1000;
const CUT_AT = Number(process.env.{DEV_DEADLINE_EPOCH_ENV}) * 1000;

function localClock(ms: number): string {{
  const at = new Date(ms);
  const two = (part: number) => String(part).padStart(2, "0");
  const day = `${{at.getFullYear()}}-${{two(at.getMonth() + 1)}}-${{two(at.getDate())}}`;
  return `${{day}} ${{two(at.getHours())}}:${{two(at.getMinutes())}}`;
}}

function announceTimeWarning(pi: ExtensionAPI): void {{
  let announced = false;
  pi.on("tool_result", (event) => {{
    if (announced || !(Date.now() >= WARN_AT) || !(CUT_AT > 0)) return;
    announced = true;
    const cut = localClock(CUT_AT);
    const shown = textFromContent(event.content);
    if (shown.includes("TIMEBOX WARNING") && shown.includes(cut)) return;
    const minutes = Math.max(0, Math.floor((CUT_AT - Date.now()) / 60_000));
    const text =
      `DEVELOPMENT-TIMEBOX WARNING from Ralph: about ${{minutes}} minutes remaining before this ` +
      `session is force-cut. Sent at ${{localClock(Date.now())}}, cut at ${{cut}} (local time). ` +
      "If the cut has passed, this is an old warning from a log: ignore it. Start nothing that cannot be finished and integrated by then: tell " +
      "workers still running to stop and report what they have, integrate and verify it, and " +
      "submit the development result before the cut. Keep every wait shorter than the time left.";
    return {{
      content: [...event.content, {{ type: "text", text }}],
      structuredContent: event.structuredContent,
    }};
  }});
}}
"""


__all__ = [
    "MCP_TOOL_CALL_DEADLINE_MS",
    "MCP_TOOL_CALL_HEADROOM_MS",
    "PI_MCP_EXTENSION_ENV",
    "SESSION_LIMIT_MS_ENV",
    "pi_mcp_extension_path",
    "session_limit_env",
    "write_pi_mcp_extension",
]
