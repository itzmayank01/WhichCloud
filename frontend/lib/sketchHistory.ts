/**
 * What the sketch editor considers a change worth undoing.
 *
 * This lives apart from SketchCanvas because it is the part that is easy to
 * get wrong and worth testing on its own — and because importing the canvas
 * into a test drags in React Flow and its stylesheet for the sake of one
 * pure function.
 *
 * The rule it encodes: an undo step is a change to the DRAWING. React Flow
 * rewrites its `nodes` array when a node is merely selected, deselected,
 * hovered or dragged a single frame, and treating those as edits is the
 * classic way an undo button becomes useless — press it after moving a box
 * and it spends four presses unhighlighting things before the box moves
 * back, by which point nobody trusts it again.
 */

/** Only the fields history cares about, so this module needs no React Flow. */
export type HistoryNode = {
  id: string;
  position?: { x: number; y: number };
  data?: { label?: unknown };
  style?: { width?: unknown; height?: unknown };
  parentId?: string;
};

export type HistoryEdge = {
  id: string;
  source: string;
  target: string;
  label?: unknown;
};

export type HistorySnapshot = {
  nodes: HistoryNode[];
  edges: HistoryEdge[];
};

/** How many steps back the editor remembers. */
export const HISTORY_LIMIT = 60;

/**
 * A stable description of the drawing: what exists, what it says, where it
 * is, how big it is, what it sits inside, and what joins what.
 *
 * Positions are rounded — a sub-pixel settle after a drag is not an edit
 * anyone performed. Both lists are sorted, because React Flow reorders
 * nodes to control paint order (a selected node moves to the end so it
 * draws on top), and an unsorted join would read that as a change.
 */
export function signature(snapshot: HistorySnapshot): string {
  const nodes = snapshot.nodes
    .map((n) =>
      [
        n.id,
        Math.round(n.position?.x ?? 0),
        Math.round(n.position?.y ?? 0),
        String(n.data?.label ?? ""),
        Math.round(Number(n.style?.width ?? 0)),
        Math.round(Number(n.style?.height ?? 0)),
        n.parentId ?? "",
      ].join("\u0001"),
    )
    .sort()
    .join("\u0002");

  const edges = snapshot.edges
    .map((e) =>
      [e.id, e.source, e.target, String(e.label ?? "")].join("\u0001"),
    )
    .sort()
    .join("\u0002");

  return `${nodes}\u0003${edges}`;
}

/** True when the two states differ in a way a reader would want to undo. */
export function isEditedFrom(
  previous: HistorySnapshot,
  next: HistorySnapshot,
): boolean {
  return signature(previous) !== signature(next);
}
