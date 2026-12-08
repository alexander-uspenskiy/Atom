import { Cpu } from "lucide-react";
import { useSystem } from "../api/hooks";
import { Card, CardHeader } from "./ui/Card";

const gb = (b: number) => (b >= 1e11 ? `${(b / 1e9).toFixed(0)} GB` : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

function Bar({ pct }: { pct: number }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded bg-line">
      <div className="h-full bg-accent" style={{ width: `${Math.max(1, Math.min(100, pct))}%` }} />
    </div>
  );
}

export function SystemLoad() {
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
