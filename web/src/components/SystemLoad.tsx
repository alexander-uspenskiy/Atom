import { Cpu } from "lucide-react";
import { useSystem, useSystemHistory } from "../api/hooks";
import type { SysSample } from "../api/types";
import { Card, CardHeader } from "./ui/Card";

const gb = (b: number) => (b >= 1e11 ? `${(b / 1e9).toFixed(0)} GB` : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

function Bar({ pct }: { pct: number }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded bg-line">
      <div className="h-full bg-accent" style={{ width: `${Math.max(1, Math.min(100, pct))}%` }} />
    </div>
  );
}

function Graph({ title, now, samples, total, total_label, main, atom }: {
  title: string; now: string; samples: SysSample[]; total: number; total_label: string;
  main: (s: SysSample) => number | undefined; atom: (s: SysSample) => number | undefined;
}) {
  const W = 400, H = 70;
  const t1 = Date.now() / 1000, t0 = t1 - 24 * 3600;
  const path = (f: (s: SysSample) => number | undefined, close: boolean) => {
    const pts = samples.map((s) => ({ x: ((s.t - t0) / (t1 - t0)) * W, y: f(s) })).filter((p): p is { x: number; y: number } => p.y != null && p.x >= 0);
    if (pts.length < 2) return "";
    const line = pts.map((p, i) => `${i ? "L" : "M"}${p.x.toFixed(1)},${(H - Math.min(1, p.y / total) * H).toFixed(1)}`).join("");
    return close ? `${line}L${pts[pts.length - 1].x.toFixed(1)},${H}L${pts[0].x.toFixed(1)},${H}Z` : line;
  };
  const vals = samples.map(main).filter((v): v is number => v != null);
  const peak = vals.length ? Math.max(...vals) : 0;
  return (
    <div>
      <div className="mb-1 flex justify-between"><span>{title}</span><span className="font-mono">{now}</span></div>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-[70px] w-full rounded border border-line bg-bg">
        {[0.25, 0.5, 0.75].map((g) => <line key={g} x1="0" x2={W} y1={H * g} y2={H * g} stroke="currentColor" className="text-line" strokeWidth="0.5" vectorEffect="non-scaling-stroke" />)}
        <path d={path(main, true)} className="fill-accent/20" />
        <path d={path(main, false)} fill="none" className="stroke-accent" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
        <path d={path(atom, false)} fill="none" className="stroke-amber-500" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="mt-0.5 flex justify-between text-[10px] text-muted">
        <span>24 h ago</span><span>peak {peak ? (total_label === "%" ? `${Math.round(peak)}%` : gb(peak)) : "–"} · scale 0–{total_label === "%" ? "100%" : gb(total)}</span><span>now</span>
      </div>
    </div>
  );
}

export function SystemLoad() {
  const hist = useSystemHistory().data?.samples ?? [];
  const last = hist[hist.length - 1];
  const q = useSystem();
  const d = q.data;
  return (
    <Card>
      <CardHeader title="System load" icon={<Cpu className="h-3.5 w-3.5" />} />
      {!d ? (
        <p className="px-3 py-2.5 text-xs text-muted">{q.error ? "Could not read system load." : "Loading…"}</p>
      ) : (
        <div className="space-y-3 px-3 py-2.5 text-xs">
          <table className="w-full">
            <thead className="text-left text-muted">
              <tr><th className="font-normal">Processes</th><th className="text-right font-normal">Count</th><th className="text-right font-normal">CPU</th><th className="text-right font-normal">Memory</th></tr>
            </thead>
            <tbody className="font-mono tabular-nums">
              {d.groups.map((g) => (
                <tr key={g.key}>
                  <td className="py-0.5 font-sans">{g.label}</td>
                  <td className="text-right">{g.processes || "–"}</td>
                  <td className="text-right">{g.processes ? `${g.cpu_percent}%` : "–"}</td>
                  <td className="text-right">{g.processes ? gb(g.rss_bytes) : "–"}</td>
                </tr>
              ))}
              <tr className="border-t border-line font-semibold">
                <td className="py-0.5 font-sans">Atom total</td>
                <td className="text-right">{d.total.processes}</td>
                <td className="text-right">{d.total.cpu_percent}%</td>
                <td className="text-right">{gb(d.total.rss_bytes)}</td>
              </tr>
            </tbody>
          </table>
          <p className="text-muted">CPU is % of one core (100% = one core busy; {d.cpu_count} cores total). Memory is resident (RSS); the model file is memory-mapped, so part of it may be counted as cache.</p>
          <div>
            <div className="mb-1 flex justify-between"><span>Machine memory in use</span><span className="font-mono">{gb(d.memory.used_bytes)} / {gb(d.memory.total_bytes)}</span></div>
            <Bar pct={(d.memory.used_bytes / (d.memory.total_bytes || 1)) * 100} />
          </div>
          <div>
            <div className="mb-1 flex justify-between"><span>Machine CPU load (1 / 5 / 15 min)</span><span className="font-mono">{d.load_avg.join(" / ")}</span></div>
            <Bar pct={(d.load_avg[0] / d.cpu_count) * 100} />
          </div>
          <div className="space-y-3 border-t border-line pt-3">
            <div className="flex items-center gap-3 text-muted">
              <span>History, last 24 h</span>
              <span className="flex items-center gap-1"><i className="inline-block h-0.5 w-3 bg-accent" />machine</span>
              <span className="flex items-center gap-1"><i className="inline-block h-0.5 w-3 bg-amber-500" />Atom</span>
            </div>
            {hist.length < 2 ? <p className="text-muted">Collecting samples (one per minute)…</p> : (<>
              <Graph title="CPU" now={last ? `${last.cpu}% machine · ${last.cpu_atom}% Atom` : ""} samples={hist} total={100} total_label="%" main={(s) => s.cpu} atom={(s) => s.cpu_atom} />
              <Graph title="Memory" now={last ? `${gb(last.mem)} machine · ${gb(last.mem_atom)} Atom` : ""} samples={hist} total={last?.mem_total || 1} total_label="B" main={(s) => s.mem} atom={(s) => s.mem_atom} />
              {last?.disk_total && <Graph title="Disk" now={`${gb(last.disk_used ?? 0)} used · ${gb(last.disk_atom ?? 0)} Atom data`} samples={hist} total={last.disk_total} total_label="B" main={(s) => s.disk_used} atom={(s) => s.disk_atom} />}
            </>)}
          </div>
          {d.disk && (
            <div>
              <div className="mb-1 flex justify-between"><span>Atom data on disk</span><span className="font-mono">{gb(d.disk.data_bytes)} · {gb(d.disk.volume_free_bytes)} free of {gb(d.disk.volume_total_bytes)}</span></div>
              <Bar pct={(d.disk.data_bytes / (d.disk.volume_total_bytes || 1)) * 100} />
              <p className="mt-1 font-mono text-muted">{Object.entries(d.disk.breakdown).filter(([, v]) => v > 0).map(([k, v]) => `${k} ${gb(v)}`).join(" · ")}</p>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
