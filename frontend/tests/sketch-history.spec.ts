import { test, expect } from "@playwright/test";
import {
  signature,
  isEditedFrom,
  HISTORY_LIMIT,
  type HistorySnapshot,
} from "@/lib/sketchHistory";

/**
 * What the sketch editor counts as an undoable change.
 *
 * The editor had no undo at all: the only way back from a wrong move was
 * "start again from the priced layout", which discards everything. So the
 * price of one mistake was the whole sketch, and the rational response to
 * that is to stop experimenting.
 *
 * Adding undo is easy to do badly, and it fails in a specific way: React
 * Flow rewrites its `nodes` array when a node is merely selected, hovered or
 * dragged one frame. Treat those as edits and the button still exists, still
 * lights up, and spends its first four presses unhighlighting things before
 * the reader's actual edit comes back — at which point nobody trusts it.
 * These tests are mostly about what must NOT register.
 */

function node(over: Partial<HistorySnapshot["nodes"][number]> = {}) {
  return {
    id: "n1",
    position: { x: 100, y: 200 },
    data: { label: "Database" },
    style: { width: 190, height: 52 },
    ...over,
  };
}

const BASE: HistorySnapshot = {
  nodes: [node(), node({ id: "n2", position: { x: 400, y: 200 } })],
  edges: [{ id: "e1", source: "n1", target: "n2" }],
};

test.describe("things that are not edits", () => {
  test("selecting a node is not an edit", () => {
    const selected = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, selected: true } : n,
      ),
    };
    expect(isEditedFrom(BASE, selected)).toBe(false);
  });

  test("dragging flags and measurements are not edits", () => {
    const mid = {
      ...BASE,
      nodes: BASE.nodes.map((n) => ({
        ...n,
        dragging: true,
        measured: { width: 190, height: 52 },
      })),
    };
    expect(isEditedFrom(BASE, mid)).toBe(false);
  });

  test("reordering nodes is not an edit", () => {
    /* React Flow moves a node to the end of the array so it paints on top
       of its neighbours. That is paint order, not a change to the drawing. */
    const reordered = { ...BASE, nodes: [...BASE.nodes].reverse() };
    expect(isEditedFrom(BASE, reordered)).toBe(false);
  });

  test("a sub-pixel settle after a drag is not an edit", () => {
    const settled = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, position: { x: 100.4, y: 199.8 } } : n,
      ),
    };
    expect(isEditedFrom(BASE, settled)).toBe(false);
  });
});

test.describe("things that are edits", () => {
  test("moving a node", () => {
    const moved = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, position: { x: 140, y: 200 } } : n,
      ),
    };
    expect(isEditedFrom(BASE, moved)).toBe(true);
  });

  test("renaming a node", () => {
    const renamed = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, data: { label: "Primary database" } } : n,
      ),
    };
    expect(isEditedFrom(BASE, renamed)).toBe(true);
  });

  test("adding and deleting a node", () => {
    const added = { ...BASE, nodes: [...BASE.nodes, node({ id: "n3" })] };
    expect(isEditedFrom(BASE, added)).toBe(true);
    expect(isEditedFrom(added, BASE)).toBe(true);
  });

  test("resizing a boundary", () => {
    const resized = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, style: { width: 300, height: 52 } } : n,
      ),
    };
    expect(isEditedFrom(BASE, resized)).toBe(true);
  });

  test("moving a node into a boundary", () => {
    /* Nesting changes what the diagram claims — a database inside a private
       subnet says something a database beside it does not. */
    const nested = {
      ...BASE,
      nodes: BASE.nodes.map((n) =>
        n.id === "n1" ? { ...n, parentId: "box:1" } : n,
      ),
    };
    expect(isEditedFrom(BASE, nested)).toBe(true);
  });

  test("drawing, relabelling and removing an arrow", () => {
    const drawn = {
      ...BASE,
      edges: [...BASE.edges, { id: "e2", source: "n2", target: "n1" }],
    };
    const relabelled = {
      ...BASE,
      edges: [{ ...BASE.edges[0], label: "replicates" }],
    };
    const removed = { ...BASE, edges: [] };

    expect(isEditedFrom(BASE, drawn)).toBe(true);
    expect(isEditedFrom(BASE, relabelled)).toBe(true);
    expect(isEditedFrom(BASE, removed)).toBe(true);
  });

  test("two different nodes swapping positions", () => {
    /* Sorting the signature must not make this invisible: the set of
       positions is unchanged, but which box sits where has swapped. */
    const swapped = {
      ...BASE,
      nodes: [
        node({ id: "n1", position: { x: 400, y: 200 } }),
        node({ id: "n2", position: { x: 100, y: 200 } }),
      ],
    };
    expect(isEditedFrom(BASE, swapped)).toBe(true);
  });
});

test("a label containing the separator cannot forge a match", () => {
  /* Signatures are joined strings, so a label carrying the join character
     could otherwise make two different drawings look identical and silently
     lose an undo step. */
  const a = {
    nodes: [node({ data: { label: "a:1" } })],
    edges: [],
  };
  const b = {
    nodes: [node({ data: { label: "a" } }), node({ id: "n9" })],
    edges: [],
  };
  expect(signature(a)).not.toBe(signature(b));
});

test("the history is bounded", () => {
  /* Snapshots hold whole node arrays. Unbounded, a long editing session
     keeps every version of the diagram in memory for as long as the tab is
     open. */
  expect(HISTORY_LIMIT).toBeGreaterThan(10);
  expect(HISTORY_LIMIT).toBeLessThanOrEqual(200);
});
