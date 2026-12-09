import type { GhostEntry, ReportDiff, Risk } from "@/lib/api";
import { int, riskLabel, timeAgo, usd } from "@/lib/format";
import { Badge } from "@/components/ui/badge";

function riskVariant(risk: Risk) {
  return risk === "HIGH"
    ? "destructive"
    : risk === "MED"
      ? "warning"
      : "secondary";
}

function signedUsd(n: number): string {
  if (n === 0) return "$0";
  return `${n > 0 ? "+" : "-"}${usd(Math.abs(n))}`;
}

function signedInt(n: number): string {
  if (n === 0) return "0";
  return `${n > 0 ? "+" : "-"}${int(Math.abs(n))}`;
}

function ghostLabel(g: GhostEntry): string {
  return g.ghost_kind === "symbol" && g.name
    ? `${g.path} — ${g.name}`
    : g.path;
}

/** What moved since the previous analysis of the same repo, from the
 * report's `diff` section (v2 item 3). A first analysis has no diff
 * and renders nothing; a null diff means the previous report could
 * not be compared, which is said plainly instead of hidden. */
export default function DiffView({
  diff,
}: {
  diff: ReportDiff | null | undefined;
}) {
  if (diff === undefined) return null;
  if (diff === null) {
    return (
      <section
        aria-label="Changes since the last analysis"
        className="mt-10"
      >
        <h2 className="text-xl font-semibold tracking-tight">
          What changed
        </h2>
        <p className="mt-2 text-sm text-ink-soft">
          The previous report was made with an older report format, so
          it cannot be compared with this one.
        </p>
      </section>
    );
  }

  const moved =
    diff.new_ghosts.length +
    diff.resolved_ghosts.length +
    diff.risk_moves.length;

  return (
    <section aria-label="Changes since the last analysis" className="mt-10">
      <h2 className="text-xl font-semibold tracking-tight">What changed</h2>
      <p className="mt-1 text-sm text-ink-soft">
        Compared with the analysis from {timeAgo(diff.old_generated_at)}.
      </p>

      {moved === 0 ? (
        <p className="mt-4 text-sm">
          Nothing changed since the last analysis.
        </p>
      ) : (
        <>
          <p className="mt-4 max-w-3xl text-sm leading-relaxed">
            {diff.new_ghosts.length} new{" "}
            {diff.new_ghosts.length === 1 ? "ghost" : "ghosts"},{" "}
            {diff.resolved_ghosts.length} resolved,{" "}
            {diff.risk_moves.length} risk{" "}
            {diff.risk_moves.length === 1 ? "move" : "moves"}. Est. burn{" "}
            {signedUsd(diff.annual_burn_usd_delta)}/yr, ghost LOC{" "}
            {signedInt(diff.ghost_loc_delta)}.
          </p>

          {diff.new_ghosts.length > 0 && (
            <div className="mt-6">
              <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-soft">
                New ghosts
              </h3>
              <ul className="mt-2 divide-y divide-line border-y border-line">
                {diff.new_ghosts.map((g) => (
                  <li
                    key={`${g.ghost_kind}:${g.path}:${g.name ?? ""}`}
                    className="flex flex-wrap items-center justify-between gap-3 py-3"
                  >
                    <p className="font-mono text-sm">{ghostLabel(g)}</p>
                    <p className="flex items-center gap-3 text-sm text-ink-soft">
                      <Badge variant={riskVariant(g.risk)}>
                        {riskLabel(g.risk)} risk
                      </Badge>
                      <span className="tabular-nums">
                        {int(g.loc)} LOC, {usd(g.annual_saving_usd)}/yr
                      </span>
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {diff.resolved_ghosts.length > 0 && (
            <div className="mt-6">
              <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-soft">
                Resolved
              </h3>
              <ul className="mt-2 divide-y divide-line border-y border-line">
                {diff.resolved_ghosts.map((g) => (
                  <li
                    key={`${g.ghost_kind}:${g.path}:${g.name ?? ""}`}
                    className="flex flex-wrap items-center justify-between gap-3 py-3"
                  >
                    <p className="font-mono text-sm text-ink-soft line-through">
                      {ghostLabel(g)}
                    </p>
                    <p className="text-sm tabular-nums text-ink-soft">
                      was {riskLabel(g.risk)} risk, {int(g.loc)} LOC,{" "}
                      {usd(g.annual_saving_usd)}/yr
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {diff.risk_moves.length > 0 && (
            <div className="mt-6">
              <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-soft">
                Risk moves
              </h3>
              <ul className="mt-2 divide-y divide-line border-y border-line">
                {diff.risk_moves.map((m) => (
                  <li
                    key={`${m.ghost_kind}:${m.path}:${m.name ?? ""}`}
                    className="flex flex-wrap items-center justify-between gap-3 py-3"
                  >
                    <p className="font-mono text-sm">
                      {m.ghost_kind === "symbol" && m.name
                        ? `${m.path} — ${m.name}`
                        : m.path}
                    </p>
                    <p className="flex items-center gap-2 text-sm">
                      <Badge variant={riskVariant(m.old_risk)}>
                        {riskLabel(m.old_risk)}
                      </Badge>
                      <span aria-hidden className="text-ink-soft">
                        →
                      </span>
                      <Badge variant={riskVariant(m.new_risk)}>
                        {riskLabel(m.new_risk)}
                      </Badge>
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
