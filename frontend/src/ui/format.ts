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
