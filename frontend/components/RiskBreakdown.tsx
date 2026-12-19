import type { GhostEntry, Risk } from "@/lib/api";
import { breakdownByDirectory, breakdownByTier } from "@/lib/breakdown";
import { int, pct, riskLabel, usd } from "@/lib/format";

const TIER_BAR: Record<Risk, string> = {
  HIGH: "bg-red-500",
  MED: "bg-amber",
  LOW: "bg-accent",
};

/** Where the burn sits: by risk tier and by directory (v2 item 8).
 * Bars are burn share, solid fills only. */
export default function RiskBreakdown({ ghosts }: { ghosts: GhostEntry[] }) {
  if (ghosts.length === 0) return null;
  const tiers = breakdownByTier(ghosts);
  const directories = breakdownByDirectory(ghosts);
  const totalBurn = tiers.reduce((sum, t) => sum + t.annualBurnUsd, 0);
  const maxDirBurn = Math.max(...directories.map((d) => d.annualBurnUsd), 1);

  return (
    <section aria-label="Risk breakdown" className="mt-10">
      <h2 className="text-xl font-semibold tracking-tight">Risk breakdown</h2>
      <div className="mt-4 grid grid-cols-1 gap-8 md:grid-cols-2">
        <div>
          <h3 className="text-sm font-medium text-ink-soft">By risk tier</h3>
          <ul className="mt-3 space-y-4">
            {tiers.map((t) => (
              <li key={t.risk}>
                <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                  <span className="font-medium capitalize">
                    {riskLabel(t.risk)} risk
                  </span>
                  <span className="tabular-nums text-ink-soft">
                    {int(t.ghosts)} ghosts, {int(t.ghostLoc)} LOC,{" "}
                    {usd(t.annualBurnUsd)}/yr ({pct(t.annualBurnUsd, totalBurn)})
                  </span>
                </div>
                <div
                  className="mt-1.5 h-2 rounded bg-surface-2"
                  role="img"
                  aria-label={`${riskLabel(t.risk)} risk is ${pct(t.annualBurnUsd, totalBurn)} of annual burn`}
                >
                  <div
                    className={`h-2 rounded ${TIER_BAR[t.risk]}`}
                    style={{
                      width: totalBurn
                        ? `${Math.max(1, (t.annualBurnUsd / totalBurn) * 100)}%`
                        : "0%",
                    }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <h3 className="text-sm font-medium text-ink-soft">By directory</h3>
          <ul className="mt-3 space-y-4">
            {directories.map((d) => (
              <li key={d.directory}>
                <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                  <span className="font-mono text-[13px]">{d.directory}</span>
                  <span className="tabular-nums text-ink-soft">
                    {int(d.ghosts)} ghosts, {int(d.ghostLoc)} LOC,{" "}
                    {usd(d.annualBurnUsd)}/yr
                  </span>
                </div>
                <div className="mt-1.5 h-2 rounded bg-surface-2">
                  <div
                    className="h-2 rounded bg-accent"
                    style={{
                      width: `${Math.max(1, (d.annualBurnUsd / maxDirBurn) * 100)}%`,
                    }}
                  />
                </div>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}
