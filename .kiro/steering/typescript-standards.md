---
inclusion: fileMatch
fileMatchPattern: 'frontend/**/*.{ts,tsx}'
---

# TypeScript / frontend standards

Applies to all TypeScript under `frontend/`. Run every command from inside
`frontend/`. Each tool below has a one-line explanation of its job.

## Tooling (non-negotiable)

- **Bun** — installs packages and runs scripts/tests. Use `bun install`,
  `bun run <script>`, `bun test`. Do not use `npm`, `yarn`, or `pnpm`; that keeps
  one lockfile (`bun.lock`, committed).
- **Vite** — bundles the app and runs the dev server. `bun run build` runs `tsc`
  (type check) then `vite build` (production bundle).
- **Biome** — one tool that both **formats** and **lints** TypeScript. We use
  Biome instead of Prettier + ESLint so there is a single config and a single
  command for each job (less to learn, less to break). Config lives in
  `biome.json`.
- **TypeScript (`tsc`)** — the type checker. The build fails if types do not
  check.

## package.json scripts (expected)

```json
{
  "scripts": {
    "dev": "vite",
    "build": "tsc --noEmit && vite build",
    "preview": "vite preview",
    "format": "biome format --write .",
    "lint": "biome check .",
    "test": "bun test --coverage"
  }
}
```

`bun test --coverage` must enforce **100%** coverage. Set the threshold in
`bunfig.toml` so the run fails below it:

```toml
[test]
coverage = true
coverageThreshold = 1.0   # 100% — fail the run on any gap
```

## Required local checks before committing

```bash
bun run format
bun run lint
bun run build          # includes the type check
bun test --coverage    # fails under 100% coverage
```

All must pass. CI runs the same checks.

## Style

- **Strict TypeScript.** `tsconfig.json` has `"strict": true`. No implicit
  `any`; type function params and return values.
- Let **Biome** own formatting — do not hand-format or argue with it. Run
  `bun run format` before committing.
- Prefer `const`; use `let` only when reassigning; never `var`.
- Use ES modules (`import`/`export`), not CommonJS `require`.
- Name things clearly: `camelCase` for variables/functions, `PascalCase` for
  types/classes, `UPPER_SNAKE_CASE` for module constants.
- Keep DOM/UI code small and in `src/`. Centralize API calls (to `/api/*`) in
  one small module rather than scattering `fetch` everywhere.
- Handle fetch/network errors explicitly; do not let promise rejections go
  unhandled.

## API contract

The frontend talks to the backend only over the HTTP API. Type the
request/response shapes to match the backend's Pydantic/SQLModel models, and
keep those types in one small module so the contract lives in a single place.

## Tests

- Use **`bun test`** (Bun's built-in Jest-like runner). Put tests next to the
  code as `*.test.ts` or under a `tests/` folder.
- Keep frontend tests lightweight: cover utility/formatting logic and the API
  client's request/response handling. Heavy end-to-end browser testing is out of
  scope for this demo.

## Coverage (100%, enforced)

- Coverage must be **100%** — the build fails below it. Run tests with
  `bun test --coverage` and set `coverageThreshold = 1.0` in `bunfig.toml` so a
  gap fails the run. Do not lower the threshold.
- Reaching 100% means testing both success and error paths (failed fetches,
  non-OK responses, bad input), not just the happy path.
- If a line genuinely cannot be covered, exclude it narrowly (e.g. an
  istanbul-style `/* c8 ignore next */` pragma) rather than dropping the global
  threshold. Keep these rare and justified.
