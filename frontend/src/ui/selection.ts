/**
 * Tracks the console's current team and project selection.
 *
 * The console's dropdowns drive this store, and the per-team / per-project
 * panels read from it, so you select a team and project once instead of pasting
 * ids into every panel. Subscribers re-render when either selection changes.
 */

export interface Selection {
  teamId: string;
  projectId: string;
}

export class SelectionStore {
  private teamId: string;
  private projectId: string;
  private readonly listeners = new Set<(selection: Selection) => void>();

  constructor() {
    this.teamId = "";
    this.projectId = "";
  }

  get teamIdValue(): string {
    return this.teamId;
  }

  get projectIdValue(): string {
    return this.projectId;
  }

  /** Select a team; clears any project selection (it belonged to the old team). */
  setTeam(teamId: string): void {
    this.teamId = teamId;
    this.projectId = "";
    this.notify();
  }

  /** Select a project within the current team. */
  setProject(projectId: string): void {
    this.projectId = projectId;
    this.notify();
  }

  subscribe(listener: (selection: Selection) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private notify(): void {
    for (const listener of this.listeners) {
      listener({ teamId: this.teamId, projectId: this.projectId });
    }
  }
}
