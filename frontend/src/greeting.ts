/**
 * Build the greeting banner text shown in the Paperstein UI.
 *
 * Pure and deterministic: given a name it returns the banner string,
 * falling back to a generic greeting when the name is blank.
 */
export function greeting(name: string): string {
  const trimmed = name.trim();
  if (trimmed.length === 0) {
    return "Hello from Paperstein!";
  }
  return `Hello, ${trimmed}, from Paperstein!`;
}
