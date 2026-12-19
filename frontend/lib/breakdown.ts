// Risk breakdown aggregation for the report dashboard (v2 item 8).
// Every number traces to a ghost entry in the report JSON; nothing is
// estimated here that the report does not already carry.

import type { GhostEntry, Risk } from "@/lib/api";

export interface TierBreakdown {
  risk: Risk;
  ghosts: number;
  ghostLoc: number;
  annualBurnUsd: number;
}

export interface DirectoryBreakdown {
  directory: string;
  ghosts: number;
  ghostLoc: number;
  annualBurnUsd: number;
}

const TIERS: Risk[] = ["HIGH", "MED", "LOW"];

/** Directory a ghost belongs to: up to two leading path segments, so
 * `services/reporting/v1/old.py` groups under `services/reporting`
 * and a root file under `(root)`. A directory ghost (trailing slash)
 * groups under itself, trimmed to the same two segments. */
export function ghostDirectory(path: string): string {
  const segments = path.split("/").filter(Boolean);
  const dirs = path.endsWith("/") ? segments : segments.slice(0, -1);
  return dirs.length ? dirs.slice(0, 2).join("/") : "(root)";
}

export function breakdownByTier(ghosts: GhostEntry[]): TierBreakdown[] {
  return TIERS.map((risk) => {
    const rows = ghosts.filter((g) => g.risk === risk);
    return {
      risk,
      ghosts: rows.length,
      ghostLoc: rows.reduce((sum, g) => sum + g.loc, 0),
      annualBurnUsd: rows.reduce((sum, g) => sum + g.annual_saving_usd, 0),
    };
  });
}

export function breakdownByDirectory(
  ghosts: GhostEntry[],
  limit = 8,
): DirectoryBreakdown[] {
  const byDir = new Map<string, DirectoryBreakdown>();
  for (const g of ghosts) {
    const directory = ghostDirectory(g.path);
    const row = byDir.get(directory) ?? {
      directory,
      ghosts: 0,
      ghostLoc: 0,
      annualBurnUsd: 0,
    };
    row.ghosts += 1;
    row.ghostLoc += g.loc;
    row.annualBurnUsd += g.annual_saving_usd;
    byDir.set(directory, row);
  }
  return Array.from(byDir.values())
    .sort((a, b) => b.annualBurnUsd - a.annualBurnUsd || b.ghostLoc - a.ghostLoc)
    .slice(0, limit);
}
