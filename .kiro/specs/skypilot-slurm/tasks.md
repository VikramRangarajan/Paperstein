# Tasks (one PR each, merged in order)

- [x] 1. `docs/skypilot-slurm-spec`: this spec.
- [x] 2. `chore/skypilot-0.14`: bump `skypilot` to `>=0.14.2`, refresh `uv.lock`, fix any
      API drift in `_RealSkyClient`. Covers R1.
- [x] 3. `feat/skypilot-infra-config`: `infra` config, CPU-default accelerator, enforced
      time limit, `workdir` upload. Covers R2, R3, R5.
- [x] 4. `feat/skypilot-remote-run`: uv bootstrap, metrics-in-log return path, per-run
      cluster name and guaranteed teardown. Covers R4, R6, R7.
- [x] 5. `test/skypilot-live-smoke`: `live` marker, smoke test against Scholar, README
      docs. Covers R9, R10. Run against the real cluster before opening the PR.
- [x] 6. `feat/agent-prompt-compute`: prompt reflects the real envelope. Covers R8.
- [x] 7. Paper reproduction run on Scholar with the full stack. Covers R11. Results in
      `results.md`.

Fixes found during task 7 (each its own PR): scratch workdir and V100 docs (#87), fork into
the GitHub org (#88), SkyPilot usage telemetry hang (#89), agent MCP endpoint (#90), one fork
per repo with a branch per project and a reported repo URL (#91), startup recovery of
interrupted work (#92, #93).
