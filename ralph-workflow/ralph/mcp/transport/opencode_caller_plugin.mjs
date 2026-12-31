const LOOKUP_LIMIT_MS = 5_000;
const MARK = "ralph_caller";
const SERVER_PREFIX = "ralph_";
const TOOLS = [
  "ralph_submit_md_artifact",
  "ralph_finalize_md_artifact",
  "ralph_discard_md_draft",
  "declare_complete",
];

export const RalphCaller = async ({ client }) => {
  const callers = new Map();

  const lookUp = async (sessionID) => {
    let timer;
    const limit = new Promise((resolve) => {
      timer = setTimeout(resolve, LOOKUP_LIMIT_MS);
    });
    try {
      const answer = await Promise.race([client.session.get({ path: { id: sessionID } }), limit]);
      const session = answer?.data;
      if (session?.id !== sessionID) return "unknown";
      return session.parentID ? "subagent" : "main";
    } catch {
      return "unknown";
    } finally {
      clearTimeout(timer);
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
      try {
        args[MARK] = caller;
      } catch {}
    },
  };
};
