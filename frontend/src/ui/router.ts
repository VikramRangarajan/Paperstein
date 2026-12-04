/**
 * A tiny client-side router over the History API.
 *
 * Routes are registered as path patterns with `:param` segments (e.g.
 * `/teams/:id`). {@link Router.resolve} matches the current path to a route and
 * extracts its params; {@link Router.navigate} pushes a new path without a full
 * reload; and the back/forward buttons are handled via `popstate`. A single
 * delegated click handler intercepts same-origin `<a data-link>` clicks so
 * normal anchors navigate in-app — real URLs, real back button, no reload.
 *
 * Security: params come from the URL and are therefore untrusted. The router
 * only ever hands them to pages as plain strings; pages render them via
 * `textContent` (never `innerHTML`), so a crafted path cannot inject markup.
 */

export interface RouteMatch {
  /** The matched pattern, e.g. `/teams/:id`. */
  pattern: string;
  /** Extracted path params, e.g. `{ id: "abc" }`. */
  params: Record<string, string>;
}

/** Convert one pattern segment into its regex source, collecting param names. */
function segmentToRegex(segment: string, names: string[]): string {
  if (segment.startsWith(":")) {
    names.push(segment.slice(1));
    return "([^/]+)";
  }
  // Escape regex metacharacters in a literal segment.
  return segment.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Compile a pattern like `/teams/:id` into a matcher. */
function compile(pattern: string): (path: string) => Record<string, string> | null {
  const names: string[] = [];
  const regexSource = pattern
    .split("/")
    .map((segment) => segmentToRegex(segment, names))
    .join("/");
  const regex = new RegExp(`^${regexSource}/?$`);
  return (path: string) => {
    const match = regex.exec(path);
    if (match === null) {
      return null;
    }
    const params: Record<string, string> = {};
    let ok = true;
    names.forEach((name, index) => {
      // decodeURIComponent so a param is the real value, not percent-encoded.
      try {
        params[name] = decodeURIComponent(match[index + 1]);
      } catch {
        // Malformed percent-escape (e.g. "%E0%A4%A"): treat as no match.
        ok = false;
      }
    });
    return ok ? params : null;
  };
}

export class Router {
  private readonly patterns: Array<{
    pattern: string;
    match: (path: string) => Record<string, string> | null;
  }> = [];
  private listener: (() => void) | null = null;
  private path: string = globalThis.location.pathname;

  /** Register a route pattern (order matters: first match wins). */
  add(pattern: string): this {
    this.patterns.push({ pattern, match: compile(pattern) });
    return this;
  }

  /** Match a path to a registered route, or null when none matches. */
  resolve(path: string): RouteMatch | null {
    for (const { pattern, match } of this.patterns) {
      const params = match(path);
      if (params !== null) {
        return { pattern, params };
      }
    }
    return null;
  }

  /** The current in-app path (tracked internally, seeded from the URL). */
  currentPath(): string {
    return this.path;
  }

  /** Swap the current path in place (no new history entry); notify unless `notify` is false. */
  replace(path: string, notify = true): void {
    this.path = path;
    globalThis.history.replaceState({}, "", path);
    if (notify) {
      this.listener?.();
    }
  }

  /** Push a new path (no reload) and notify the listener, unless unchanged. */
  navigate(path: string): void {
    if (path !== this.path) {
      this.path = path;
      globalThis.history.pushState({}, "", path);
    }
    this.listener?.();
  }

  /**
   * Start listening for back/forward and intercepting in-app link clicks.
   *
   * `onChange` is called on every navigation (not here — the caller renders the
   * initial route itself). Returns a teardown function.
   */
  start(onChange: () => void): () => void {
    this.listener = onChange;
    const onPopState = () => {
      // The browser has already restored the URL; sync our tracked path to it.
      this.path = globalThis.location.pathname;
      onChange();
    };
    const onClick = (event: MouseEvent) => this.handleClick(event);
    globalThis.addEventListener("popstate", onPopState);
    globalThis.document.addEventListener("click", onClick);
    return () => {
      globalThis.removeEventListener("popstate", onPopState);
      globalThis.document.removeEventListener("click", onClick);
      this.listener = null;
    };
  }

  /**
   * Intercept a plain left-click on an in-app anchor (`<a data-link href="/...">`).
   *
   * Only same-origin, unmodified left-clicks on a `data-link` anchor are
   * intercepted; everything else (new-tab, external, modified clicks) keeps the
   * browser's default so the app never traps a legitimate navigation.
   */
  private handleClick(event: MouseEvent): void {
    if (event.defaultPrevented || event.button !== 0) {
      return;
    }
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const target = event.target as Element | null;
    const anchor = target?.closest("a[data-link]") as HTMLAnchorElement | null;
    if (anchor === null) {
      return;
    }
    const href = anchor.getAttribute("href");
    if (href === null || !href.startsWith("/") || href.startsWith("//")) {
      return;
    }
    event.preventDefault();
    this.navigate(href);
  }
}
