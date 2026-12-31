# GhostCode

**Live demo: [ghostcode-shah20.vercel.app](https://ghostcode-shah20.vercel.app)**

Turns dead code into a P&L statement. Point it at a GitHub repo and get
a dependency graph, a dead-code report with real dollar numbers, and
safe auto-generated PRs that delete the dead files.

```mermaid
flowchart LR
    A[Repo URL] --> B[Ingest]
    B --> C[Graph]
    C --> D[Analyze]
    D --> E[Deliver]

    B -.-> B1[tree-sitter parses Python + JS/TS<br/>extracts imports, defs, calls]
    C -.-> C1[NetworkX directed graph<br/>entry-point analysis<br/>ghost detection]
    D -.-> D1[dead-code scorer<br/>debt engine<br/>heuristic cost model]
    E -.-> E1[versioned report JSON<br/>Next.js dashboard<br/>auto-PR on green tests]
```

Four layers, one pipeline:

1. **Ingest** (`backend/ingest/`): tree-sitter parses every Python and
   JS/TS file into symbol records (imports, definitions, calls).
   Handles src-layouts, `@/` aliases, dynamic imports, JSX, decorators.
2. **Graph** (`backend/ingest/graph.py`): a NetworkX directed graph of
   files and symbols. Entry-point analysis (tests, `__main__` guards,
   framework conventions) separates real entry points from ghosts.
3. **Analyze** (`backend/engines/`): the dead-code scorer (LOW/MED/HIGH
   risk with reasons), the debt engine (circular imports, duplicates,
   huge files), and the cost model (LOC x $0.50 x complexity, all
   parameters externalized and recorded in the report).
4. **Deliver**: a FastAPI backend (`POST /analyze`, polling, `POST /pr`
   for auto-PRs gated on sandboxed test runs) and a Next.js dashboard
   (report, graph view, file table, PR preview).

## Quickstart (under 5 minutes)

```bash
# 1. Clone and set up the backend
git clone https://github.com/abdullah129026/ghostcode
cd ghostcode/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Analyze a repo (prints the versioned report JSON)
python -m ingest.cli --report /path/to/your/repo

# 3. Or run the API
uvicorn api.app:create_app --factory --port 8000
# POST /analyze {"repo_url": "https://github.com/you/your-repo"}

# 4. Dashboard (needs NEXT_PUBLIC_API_URL pointing at the API)
cd ../frontend
npm install && npm run dev
```

Docker and Render/Vercel configs are in the repo (`backend/Dockerfile`,
`render.yaml`, `frontend/vercel.json`). The backend runs fine on
Render's free tier; cold starts are expected.

## CI use: config, suppression, exit codes

`--ghosts` and `--report` exit `3` when ghosts are found (with
`--report`, ghosts at or above the confidence threshold), `0` when
clean, `2` on bad input or bad config. A `.pre-commit-hooks.yaml`
ships at the repo root; it needs `backend/` on `PYTHONPATH` until
GhostCode is packaged for pip.

Silence a known false positive three ways:

```python
def kept():  # ghostcode: ignore
    ...
```

A `ghostcode: ignore` comment on a definition line (or the line
above) hides that symbol; one in the first five lines hides the
whole file. Or configure the analyzed repo's `pyproject.toml`:

```toml
[tool.ghostcode]
exclude = ["vendor/*", "generated/**"]
ignore_names = ["legacy_*"]
min_confidence = 0.85
```

`--exclude GLOB`, `--ignore-name GLOB`, and `--min-confidence 0..1`
do the same from the CLI. Unknown config keys are an error, not a
silent no-op.

Reports also carry a `chain_dead` tier: symbols whose only callers
are themselves unreachable from any entry point. It is separate
from ghosts and lower confidence by design, because it depends on
the entry-point set being complete.

## What it does not do (v1 scope)

- Python and JavaScript/TypeScript only.
- Public GitHub repos only (no private-repo OAuth).
- No incremental analysis, no IDE plugins, no monorepo-aware analysis.
- Auto-PR deletes whole files, and only LOW-risk ones, and only after
  your test suite passes in a sandbox. Symbols are never auto-deleted.

See `CASE_STUDY.md` for the dogfood run (including the thirteen
false-positive classes found by running GhostCode on itself) and
`docs/adr/` for the architecture decisions.

## Resume bullets

- Built a static-analysis pipeline (tree-sitter, NetworkX) that finds
  dead code in Python/JS/TS repos and prices it with a heuristic cost
  model; shipped as a FastAPI backend and Next.js dashboard.
- Cut false-positive ghost flags from 89% to ~1% by dogfooding on real
  repos; every fix covered by regression tests (220 backend tests).
- Designed a sandboxed auto-PR flow (subprocess isolation, rlimits,
  dependency install inside the sandbox) that opens deletion PRs only
  on green test runs.

## License

MIT. See `LICENSE`.
