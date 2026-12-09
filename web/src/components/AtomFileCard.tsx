import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileJson, Trash2 } from "lucide-react";
import { api } from "../api/client";
import { useAtomFile, useProjects } from "../api/hooks";
import { Button, IconButton } from "./ui/Button";
import { Card, CardHeader } from "./ui/Card";
import { useToast } from "./ui/Toast";
import { errMsg } from "../lib/format";

/** Edit .atom/atom.json: standing instructions and learned notes, for the user or for one project folder. */
export function AtomFileCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const projects = (useProjects().data ?? []).filter((p) => p.folder);
  const [pid, setPid] = useState<string>("");
  const q = useAtomFile(pid || null);
  const [text, setText] = useState("");
  useEffect(() => { if (q.data) setText(q.data.instructions); }, [q.data]);
  const save = useMutation({
    mutationFn: (body: { instructions?: string; knowledge?: { text: string; source: string; added: number }[] }) => api.saveAtomFile(pid || null, body),
    onSuccess: () => { toast.success("Saved"); void qc.invalidateQueries({ queryKey: ["atom-file"] }); },
    onError: (e) => toast.error(`Could not save: ${errMsg(e)}`),
  });
  const d = q.data;
  return (
    <Card>
      <CardHeader title="Instructions & notes (.atom/atom.json)" icon={<FileJson className="h-3.5 w-3.5" />}
        actions={
          <select value={pid} onChange={(e) => setPid(e.target.value)} className="h-7 rounded-md border border-line bg-bg px-2 text-xs">
            <option value="">User (all chats)</option>
            {projects.map((p) => <option key={p.id} value={p.id}>Project: {p.name}</option>)}
          </select>
        } />
      <div className="space-y-3 p-3 text-sm">
        <p className="text-xs text-muted">
          Stored in <code>{d?.path ?? "…"}</code>. Instructions are added to every chat{pid ? " in this project" : ""}. In a project chat type <code>/init</code> and Atom
          reads the folder (README, CLAUDE.md, config files) and saves what it learns as notes below.
        </p>
        <textarea value={text} onChange={(e) => setText(e.target.value)} rows={6} placeholder="Instructions to always follow…"
          className="w-full rounded-md border border-line bg-bg px-2 py-1.5 font-mono text-xs outline-none" />
        <div className="flex justify-end">
          <Button variant="primary" size="sm" loading={save.isPending} disabled={!d || text === d.instructions} onClick={() => save.mutate({ instructions: text })}>Save instructions</Button>
        </div>
        <div>
          <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">Notes ({d?.knowledge.length ?? 0})</div>
          {d && d.knowledge.length === 0 && <div className="text-xs text-muted">None yet.</div>}
          <ul className="space-y-1">
            {d?.knowledge.map((k, i) => (
              <li key={i} className="flex items-start gap-2 text-xs">
                <span className="flex-1">{k.text}</span>
                <IconButton label="Remove note" onClick={() => save.mutate({ knowledge: d.knowledge.filter((_, j) => j !== i) })}><Trash2 className="h-3.5 w-3.5" /></IconButton>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </Card>
  );
}
