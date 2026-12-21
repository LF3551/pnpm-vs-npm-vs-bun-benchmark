# pnpm vs. npm vs. Bun vs. Yarn Package Manager Benchmark

Reproducible monorepo benchmark accompanying the engineering guides:

- **English:** [pnpm vs npm vs Bun: Package Manager Benchmark, Monorepo Isolation & Security](https://www.alekseialeinikov.com/en/blog/topics/programming/pnpm-vs-npm-vs-bun-package-manager-benchmark)
- **Deutsch:** [pnpm vs. npm vs. Bun: Paketmanager-Benchmark, Monorepos & Supply-Chain-Sicherheit](https://www.alekseialeinikov.com/de/blog/topics/programming/pnpm-vs-npm-vs-bun-paketmanager-vergleich)

## What `benchmark.py` Measures

Across a pinned 3-workspace TypeScript monorepo (`packages/shared`, `apps/api`, `apps/web` — 13 direct packages including TypeScript, React, Vite, Fastify, Pino, Zod, ESLint, and Prettier), `benchmark.py` runs each package manager in an isolated cache/store directory across **4 iterations per scenario** (reporting the **median of the last 3** under `/usr/bin/time`):

1. **`cold_unfrozen`** — Empty cache/store, no lockfile (`npm install`, `pnpm install`, `bun install`, `yarn install --no-immutable`).
2. **`ci_frozen`** — Empty cache/store, committed lockfile (`npm ci`, `pnpm install --frozen-lockfile`, `bun install --frozen-lockfile`, `yarn install --immutable`).
3. **`warm_clean`** — Warm local cache/store, deleted `node_modules`, committed lockfile.
4. **`warm_noop`** — Warm local cache/store, intact `node_modules` and lockfile.
5. **Disk & Isolation Verification** — Physical disk usage (`du -sk`) for 1 workspace vs. 3 identical workspaces (measuring hardlink deduplication across workspaces and store), exact version resolution parity across all 13 direct dependencies (`fixtures/verify.mjs`), and phantom-dependency isolation (`apps/web` attempting to resolve a transitive `fastify` dependency).

## Requirements

- Python `3.10+` (standard library only)
- Node.js `22+` and `npm`, `pnpm`, `bun`, `yarn` on `PATH`

## Run Locally

```bash
python3 benchmark.py
```

Raw output is saved locally to `results/summary.json` (git-ignored).
