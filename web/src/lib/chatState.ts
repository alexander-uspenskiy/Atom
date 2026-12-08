import type { ChatEvent, MessageStats, PendingAction } from "../api/types";

export interface ToolView { id: string; name: string; args?: unknown; ok?: boolean; result?: unknown; done: boolean; approval?: "pending" | "approved" | "denied" }
export interface LiveMsg {
  key: string; reasoning: string; content: string; tools: ToolView[]; actions: PendingAction[];
  runIds: string[]; stats: MessageStats | null; ended: boolean;
}
export interface LiveTurn { user: string | null; userImages: string[]; msgs: LiveMsg[]; error: string | null; streaming: boolean; seq: number; note?: string | null }
export const emptyTurn: LiveTurn = { user: null, userImages: [], msgs: [], error: null, streaming: false, seq: 0 };

export type TurnAction =
  | { t: "start"; user: string; images?: string[] }
  | { t: "ev"; ev: ChatEvent }
  | { t: "end"; error?: string | null }
  | { t: "clear" };

const blank = (key: string): LiveMsg => ({ key, reasoning: "", content: "", tools: [], actions: [], runIds: [], stats: null, ended: false });
const isEmpty = (m: LiveMsg) => !m.content && !m.reasoning && !m.tools.length && !m.actions.length && !m.runIds.length;

export function turnReducer(s: LiveTurn, a: TurnAction): LiveTurn {
  switch (a.t) {
    case "start":
      return { user: a.user, userImages: a.images ?? [], msgs: [], error: null, streaming: true, seq: 0 };
    case "clear":
      return emptyTurn;
    case "end":
      return { ...s, streaming: false, note: null, error: a.error ?? s.error };
    case "ev": {
      let seq = s.seq;
      let msgs = s.msgs;
      const ensure = (): LiveMsg => {
        const last = msgs[msgs.length - 1];
        if (last && !last.ended) return last;
        const m = blank(`live-${++seq}`);
        msgs = [...msgs, m];
        return m;
      };
      const upd = (fn: (m: LiveMsg) => LiveMsg) => {
        const cur = ensure();
        msgs = msgs.map((m) => (m === cur ? fn(m) : m));
      };
      const ev = a.ev;
      switch (ev.type) {
        case "message_start": {
          const last = msgs[msgs.length - 1];
          if (!(last && !last.ended && isEmpty(last))) msgs = [...msgs, blank(`live-${++seq}`)];
          break;
        }
        case "token":
          upd((m) => (ev.channel === "reasoning" ? { ...m, reasoning: m.reasoning + ev.text } : { ...m, content: m.content + ev.text }));
          break;
        case "tool_call":
          upd((m) =>
            m.tools.some((t) => t.id === (ev.id ?? ev.name)) ? m : { ...m, tools: [...m.tools, { id: ev.id ?? `${ev.name}-${m.tools.length}`, name: ev.name, args: ev.arguments, done: false }] },
          );
          break;
        case "tool_result":
          upd((m) => {
            const idx = m.tools.findIndex((t) => (ev.id ? t.id === ev.id : t.name === ev.name && !t.done));
            if (idx < 0) return { ...m, tools: [...m.tools, { id: ev.id ?? `r-${m.tools.length}`, name: ev.name ?? "tool", ok: ev.ok, result: ev.result, done: true }] };
            const tools = m.tools.slice();
            tools[idx] = { ...tools[idx], ok: ev.ok, result: ev.result, done: true };
            return { ...m, tools };
          });
          break;
        case "approval_required":
        case "approval_resolved": {
          const state = ev.type === "approval_required" ? "pending" : ev.approved ? "approved" : "denied";
          msgs = msgs.map((m) => (m.tools.some((t) => t.id === ev.id) ? { ...m, tools: m.tools.map((t) => (t.id === ev.id ? { ...t, approval: state as ToolView["approval"] } : t)) } : m));
          break;
        }
        case "action_proposed":
          if (ev.action) upd((m) => (m.actions.some((x) => x.id === ev.action.id) ? m : { ...m, actions: [...m.actions, ev.action] }));
          break;
        case "run_started":
          upd((m) => (m.runIds.includes(ev.run_id) ? m : { ...m, runIds: [...m.runIds, ev.run_id] }));
          break;
        case "llm_end": {
          const { type: _t, ...stats } = ev;
          void _t;
          upd((m) => ({ ...m, stats }));
          break;
        }
        case "message_end":
          upd((m) => ({
            ...m, ended: true,
            content: ev.message?.content ?? m.content,
            reasoning: ev.message?.reasoning ?? m.reasoning,
            stats: ev.message?.stats ?? m.stats,
          }));
          break;
        case "compact_start":
          return { ...s, msgs, seq, note: "Summarising earlier messages to free up context…" };
        case "compacted":
          return { ...s, msgs, seq, note: null };
        case "error":
          return { ...s, msgs, seq, error: ev.detail ?? "The assistant returned an error." };
        case "done":
          return { ...s, msgs, seq, streaming: false, note: null };
      }
      return { ...s, msgs, seq };
    }
  }
}

/** Human-readable "what is the turn waiting for right now" for the status indicators. */
export function turnPhase(t: LiveTurn): string {
  if (!t.streaming) return "";
  const last = t.msgs[t.msgs.length - 1];
  const pending = last?.tools.filter((x) => !x.done) ?? [];
  if (pending.some((x) => x.approval === "pending")) return "Waiting for your approval";
  if (pending.length) {
    const n = pending[0].name;
    if (/image|vision|zoom|screenshot/i.test(n)) return `Waiting for visual model (${n})`;
    if (/run|agent/i.test(n)) return `Waiting for agent (${n})`;
    return `Running ${n}…`;
  }
  if (last && !last.ended && last.runIds.length && !last.content) return "Waiting for agent run";
  if (last?.content) return "Writing reply…";
  if (last?.reasoning) return "Thinking…";
  return "Waiting for the model…";
}
