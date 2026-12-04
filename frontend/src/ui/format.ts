/** Small pure formatting helpers shared by pages. */

const ARXIV_PREFIX = /^arxiv:\s*(\S+)$/i;
const ARXIV_BARE_ID = /^\d{4}\.\d{4,5}(?:v\d+)?$/;

/** Format a number with at most 4 decimal places, dropping trailing zeros. */
export function formatNumber(value: number): string {
  return String(Number(value.toFixed(4)));
}

/**
 * Resolve a paper/repo reference to a safe external URL, or null.
 *
 * Only http(s) URLs and `arXiv:<id>` references are linkable; anything else
 * (including `javascript:` URLs) returns null so it is shown as plain text.
 */
export function externalHref(ref: string): string | null {
  const arxiv = ARXIV_PREFIX.exec(ref.trim());
  if (arxiv !== null) {
    return `https://arxiv.org/abs/${encodeURIComponent(arxiv[1])}`;
  }
  if (ARXIV_BARE_ID.test(ref.trim())) {
    return `https://arxiv.org/abs/${ref.trim()}`;
  }
  return /^https?:\/\/\S+$/i.test(ref.trim()) ? ref.trim() : null;
}

/** Capitalise the first letter ("public" -> "Public"). */
export function capitalise(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Turn a snake_case key into readable text ("repo_expected" -> "Repo expected"). */
export function humanise(key: string): string {
  return capitalise(key.replaceAll("_", " ").trim());
}

const PAPER_REF =
  /https?:\/\/[^\s)]+|arxiv:\s*\d{4}\.\d{4,5}(?:v\d+)?|\b\d{4}\.\d{4,5}(?:v\d+)?\b/i;

/**
 * Split a paper source text into the linkable reference (arXiv id or URL) and
 * the remaining text. `ref` is null when the text holds no reference.
 */
export function splitPaperRef(text: string): { ref: string | null; rest: string } {
  const match = PAPER_REF.exec(text);
  if (match === null) {
    return { ref: null, rest: text.trim() };
  }
  const ref = match[0].replace(/[.,;]+$/, "");
  const rest = (text.slice(0, match.index) + text.slice(match.index + match[0].length))
    .replace(/\(\s*\)/g, "")
    .replace(/\s+/g, " ")
    .replace(/^[\s.,;:\-–—]+|[\s.,;:\-–—]+$/g, "");
  return { ref, rest };
}
