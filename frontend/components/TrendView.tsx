import type { TrendPoint } from "@/lib/api";
import { int, usd } from "@/lib/format";

/** Ghost trend across analysis runs (v2 item 8). One bar per run,
 * height is ghost LOC, solid fills only. Renders nothing until the
 * repo has been analyzed at least twice: one point is not a trend. */
export default function TrendView({ trend }: { trend?: TrendPoint[] }) {
  if (!trend || trend.length < 2) return null;
  const maxLoc = Math.max(...trend.map((p) => p.ghost_loc), 1);
  const first = trend[0];
  const last = trend[trend.length - 1];
  const locDelta = last.ghost_loc - first.ghost_loc;
  const burnDelta = last.annual_burn_usd - first.annual_burn_usd;
  const signed = (n: number) => `${n > 0 ? "+" : ""}${int(n)}`;

  return (
    <section aria-label="Ghost trend" className="mt-10">
      <h2 className="text-xl font-semibold tracking-tight">Ghost trend</h2>
      <p className="mt-1 text-sm text-ink-soft">
        {trend.length} analyses of this repo. Ghost LOC{" "}
        {signed(locDelta)} and annual burn{" "}
        {burnDelta > 0 ? "+" : ""}
        {usd(burnDelta)}/yr since the first run shown.
      </p>
      <div className="mt-4 flex items-end gap-2" role="img"
        aria-label={trend
          .map((p) => `${p.generated_at.slice(0, 10)}: ${int(p.ghost_loc)} ghost LOC, ${usd(p.annual_burn_usd)} a year`)
          .join("; ")}>
        {trend.map((point, i) => (
          <div key={`${point.generated_at}-${i}`}
            className="flex min-w-0 flex-1 flex-col items-center gap-1.5">
            <span className="text-xs tabular-nums text-ink-soft">
              {int(point.ghost_loc)}
            </span>
            <div className="flex h-28 w-full items-end rounded bg-surface-2">
              <div
                className="w-full rounded bg-accent"
                style={{
                  height: `${Math.max(2, (point.ghost_loc / maxLoc) * 100)}%`,
                  opacity: i === trend.length - 1 ? 1 : 0.45,
                }}
              />
            </div>
            <span className="text-xs tabular-nums text-ink-soft">
              {point.generated_at.slice(0, 10)}
            </span>
            <span className="text-xs tabular-nums text-ink-soft">
              {usd(point.annual_burn_usd)}/yr
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}
