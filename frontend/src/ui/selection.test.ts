import { describe, expect, test } from "bun:test";
import { type Selection, SelectionStore } from "./selection.ts";

describe("SelectionStore", () => {
  test("starts with no team or project", () => {
    const store = new SelectionStore();
    expect(store.teamIdValue).toBe("");
    expect(store.projectIdValue).toBe("");
  });

  test("setTeam records the team and notifies", () => {
    const store = new SelectionStore();
    const seen: Selection[] = [];
    store.subscribe((selection) => seen.push(selection));

    store.setTeam("team-1");

    expect(store.teamIdValue).toBe("team-1");
    expect(seen).toEqual([{ teamId: "team-1", projectId: "" }]);
  });

  test("setTeam clears a previously selected project", () => {
    const store = new SelectionStore();
    store.setTeam("team-1");
    store.setProject("proj-1");

    store.setTeam("team-2");

    expect(store.teamIdValue).toBe("team-2");
    expect(store.projectIdValue).toBe("");
  });

  test("setProject records the project within the team", () => {
    const store = new SelectionStore();
    store.setTeam("team-1");
    const seen: Selection[] = [];
    store.subscribe((selection) => seen.push(selection));

    store.setProject("proj-9");

    expect(store.projectIdValue).toBe("proj-9");
    expect(seen).toEqual([{ teamId: "team-1", projectId: "proj-9" }]);
  });

  test("unsubscribe stops notifications", () => {
    const store = new SelectionStore();
    const seen: Selection[] = [];
    const unsubscribe = store.subscribe((selection) => seen.push(selection));

    store.setTeam("a");
    unsubscribe();
    store.setTeam("b");

    expect(seen).toEqual([{ teamId: "a", projectId: "" }]);
  });
});
