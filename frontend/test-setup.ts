import { GlobalRegistrator } from "@happy-dom/global-registrator";

// Register a happy-dom environment so `document`/`HTMLElement` exist in
// `bun test`, letting DOM bootstrap code (src/main.ts) run under coverage.
GlobalRegistrator.register();

// Bun's coverage only reports on files loaded during the run, so an unimported
// `src/*.ts` module would silently escape the 100% gate. Eagerly load every
// non-test source module here so the whole `src/` tree is instrumented and any
// untested file fails coverage instead of passing invisibly.
const sources = new Bun.Glob("src/**/*.ts");
for (const path of sources.scanSync(import.meta.dir)) {
  if (path.endsWith(".test.ts")) {
    continue;
  }
  await import(`${import.meta.dir}/${path}`);
}
