/**
 * Holds the current demo identity: the `X-Auth-Reference` the UI sends.
 *
 * There is no real auth yet (the backend resolves this header to a seeded
 * User), so the UI just lets you type a reference like `alice` and keeps it in
 * memory and `localStorage` so a reload remembers who you are. Subscribers
 * re-render when the reference changes.
 */

const STORAGE_KEY = "paperstein.authReference";

export class SessionStore {
  private reference: string;
  private readonly listeners = new Set<(reference: string) => void>();
  private readonly storage: Storage | undefined;

  constructor(storage: Storage | undefined = globalThis.localStorage) {
    this.storage = storage;
    this.reference = storage?.getItem(STORAGE_KEY) ?? "";
  }

  /** The current auth reference (empty string when nobody is signed in). */
  get authReference(): string {
    return this.reference;
  }

  /** Set the active reference, persist it, and notify subscribers. */
  setAuthReference(reference: string): void {
    this.reference = reference;
    this.storage?.setItem(STORAGE_KEY, reference);
    for (const listener of this.listeners) {
      listener(reference);
    }
  }

  /** Subscribe to reference changes; returns an unsubscribe function. */
  subscribe(listener: (reference: string) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }
}
