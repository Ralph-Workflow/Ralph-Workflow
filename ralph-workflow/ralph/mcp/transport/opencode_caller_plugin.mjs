const LOOKUP_LIMIT_MS = 5_000;
const MARK = "ralph_caller";
const RUNNING_MARK = "ralph_running_subagents";
const DECLARE = "declare_complete";
const SERVER_PREFIX = "ralph_";
const TOOLS = [
  "ralph_submit_md_artifact",
  "ralph_finalize_md_artifact",
  "ralph_discard_md_draft",
  DECLARE,
];

const inTime = async (answer) => {
  let timer;
  const limit = new Promise((resolve) => {
    timer = setTimeout(resolve, LOOKUP_LIMIT_MS);
  });
  try {
    return await Promise.race([answer, limit]);
  } finally {
    clearTimeout(timer);
  }
};

export const RalphCaller = async ({ client }) => {
  const callers = new Map();

  const lookUp = async (sessionID) => {
    try {
      const answer = await inTime(client.session.get({ path: { id: sessionID } }));
      const session = answer?.data;
      if (session?.id !== sessionID) return "unknown";
      return session.parentID ? "subagent" : "main";
    } catch {
      return "unknown";
    }
  };

  const runningSubagents = async (sessionID) => {
    try {
      const [children, status] = await inTime(
        Promise.all([
          client.session.children({ path: { id: sessionID } }),
          client.session.status(),
        ]),
      );
      return children.data
        .filter(({ id }) => (status.data[id]?.type ?? "idle") !== "idle")
        .map(({ title }) => title);
    } catch {
      return [];
    }
  };

  const callerOf = async (sessionID) => {
    const known = callers.get(sessionID);
    if (known) return known;
    const caller = await lookUp(sessionID);
    if (caller !== "unknown") callers.set(sessionID, caller);
    return caller;
  };

  return {
    "tool.execute.before": async ({ tool, sessionID }, { args }) => {
      if (!tool.startsWith(SERVER_PREFIX)) return;
      if (!TOOLS.some((name) => tool.endsWith(name))) return;
      const caller = await callerOf(sessionID);
      const asksToEnd = caller === "main" && tool.endsWith(DECLARE);
      const running = asksToEnd ? await runningSubagents(sessionID) : [];
      try {
        args[MARK] = caller;
        delete args[RUNNING_MARK];
        if (running.length) args[RUNNING_MARK] = running;
      } catch {}
    },
  };
};
