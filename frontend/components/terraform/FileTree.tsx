"use client";

import { useMemo, useRef, useState } from "react";

/* The Terraform studio's file explorer, built from the files that exist.

   It used to be eight hand-written buttons naming fixed paths, so a file the
   generator returned under any other name was invisible, and there was no
   way to add one. Folders here are only path prefixes ("modules/vpc.tf"),
   plus `folders` -- folders someone created that hold nothing yet. */

type Node = {
  name: string;
  path: string;
  kind: "file" | "folder";
  children: Node[];
};

/** Where the generator's own files sit, in the order a reader expects
    them. Anything else -- including everything someone creates -- sorts
    after these, alphabetically. */
const ORDER = [
  "main.tf",
  "variables.tf",
  "modules",
  "outputs.tf",
  "cost_reports.tf",
  "terraform.tfvars",
  "terraform.tfvars.example",
  "environments",
  "README.md",
];

function rank(name: string): number {
  const i = ORDER.indexOf(name);
  return i === -1 ? ORDER.length : i;
}

function buildTree(paths: string[], folders: string[]): Node[] {
  const root: Node = { name: "", path: "", kind: "folder", children: [] };
  const ensureFolder = (segments: string[]): Node => {
    let node = root;
    segments.forEach((segment, i) => {
      let next = node.children.find((c) => c.kind === "folder" && c.name === segment);
      if (!next) {
        next = { name: segment, path: segments.slice(0, i + 1).join("/"), kind: "folder", children: [] };
        node.children.push(next);
      }
      node = next;
    });
    return node;
  };
  for (const folder of folders) ensureFolder(folder.split("/"));
  for (const path of paths) {
    const segments = path.split("/");
    const parent = ensureFolder(segments.slice(0, -1));
    parent.children.push({ name: segments[segments.length - 1], path, kind: "file", children: [] });
  }
  const sort = (node: Node) => {
    node.children.sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name));
    node.children.forEach(sort);
  };
  sort(root);
  return root.children;
}

/** A single path segment someone may type: letters, digits, dot, dash,
    underscore. Mirrors the server's check, which rejects anything that
    could escape the project folder when the ZIP is unpacked. */
const NAME = /^[A-Za-z0-9._-]+$/;

function FileIcon({ name }: { name: string }) {
  if (name === "main.tf") {
    return <span className="font-mono text-[11px] font-bold text-[#5C4EE5] dark:text-[#A78BFA]">&lt; &gt;</span>;
  }
  if (name === "variables.tf" || name === "outputs.tf") {
    return (
      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="2">
        <circle cx="10" cy="10" r="7" />
        <circle cx="10" cy="10" r="2.5" fill="currentColor" />
      </svg>
    );
  }
  if (name === "cost_reports.tf") {
    return (
      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 text-[#5C4EE5] shrink-0" fill="currentColor">
        <path d="M11.3 1.046A1 1 0 0112 2v5h4a1 1 0 01.82 1.573l-7 10A1 1 0 018 18v-5H4a1 1 0 01-.82-1.573l7-10a1 1 0 011.12-.38z" />
      </svg>
    );
  }
  if (name.endsWith(".md")) {
    return (
      <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 opacity-70 shrink-0" fill="none" stroke="currentColor" strokeWidth="1.75">
        <rect x="4" y="3" width="12" height="14" rx="1.5" />
        <path d="M7 7h6M7 10h6M7 13h4" />
      </svg>
    );
  }
  return <span className="font-mono text-[10px] opacity-70 shrink-0">&lt;&gt;</span>;
}

function FolderIcon() {
  return (
    <svg viewBox="0 0 20 20" className="h-3.5 w-3.5 text-amber-500/80 shrink-0" fill="currentColor">
      <path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z" />
    </svg>
  );
}

function IconButton({ title, onClick, children }: { title: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={(e) => {
        e.stopPropagation();
        onClick();
      }}
      className="rounded p-0.5 text-ink-3 hover:bg-sunk hover:text-ink"
    >
      {children}
    </button>
  );
}

const NewFileGlyph = (
  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round">
    <path d="M11 3H6a2 2 0 00-2 2v10a2 2 0 002 2h8a2 2 0 002-2V8l-5-5z" />
    <path d="M10 9v5M7.5 11.5h5" />
  </svg>
);
const NewFolderGlyph = (
  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round">
    <path d="M2 6a2 2 0 012-2h5l2 2h5a2 2 0 012 2v6a2 2 0 01-2 2H4a2 2 0 01-2-2V6z" />
    <path d="M10 9v4M8 11h4" />
  </svg>
);
const TrashGlyph = (
  <svg viewBox="0 0 20 20" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round">
    <path d="M4 6h12M8 6V4h4v2M6 6l1 10h6l1-10" />
  </svg>
);

type Draft = { parent: string; kind: "file" | "folder" };

export function FileTree({
  paths,
  folders,
  activeFile,
  onSelect,
  onCreateFile,
  onCreateFolder,
  onDelete,
}: {
  paths: string[];
  folders: string[];
  activeFile: string;
  onSelect: (path: string) => void;
  onCreateFile: (path: string) => void;
  onCreateFolder: (path: string) => void;
  /** A file path, or a folder path -- which removes everything under it. */
  onDelete: (path: string, kind: "file" | "folder") => void;
}) {
  const tree = useMemo(() => buildTree(paths, folders), [paths, folders]);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [draft, setDraft] = useState<Draft | null>(null);
  const [draftName, setDraftName] = useState("");
  const [draftError, setDraftError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  // Set once a draft is committed or cancelled. Removing the input can fire
  // its blur afterwards with the old draft still in scope, which would turn
  // an Escape into a create, or one Enter into two.
  const draftSettled = useRef(false);

  const startDraft = (parent: string, kind: "file" | "folder") => {
    draftSettled.current = false;
    setDraft({ parent, kind });
    setDraftName("");
    setDraftError("");
    if (parent) setCollapsed((c) => ({ ...c, [parent]: false }));
  };

  const cancelDraft = () => {
    draftSettled.current = true;
    setDraft(null);
  };

  const commitDraft = () => {
    if (!draft || draftSettled.current) return;
    let name = draftName.trim();
    if (!name) {
      cancelDraft();
      return;
    }
    if (!NAME.test(name) || name === "." || name === "..") {
      setDraftError("Use letters, digits, dot, dash or underscore.");
      return;
    }
    // A bare name is almost always meant as a Terraform file.
    if (draft.kind === "file" && !name.includes(".")) name = `${name}.tf`;
    const path = draft.parent ? `${draft.parent}/${name}` : name;
    const taken =
      paths.includes(path) ||
      folders.includes(path) ||
      paths.some((p) => p.startsWith(`${path}/`));
    if (taken) {
      setDraftError(`${path} already exists.`);
      return;
    }
    draftSettled.current = true;
    if (draft.kind === "file") onCreateFile(path);
    else onCreateFolder(path);
    setDraft(null);
  };

  const draftRow = (parent: string, depth: number) =>
    draft && draft.parent === parent ? (
      <div style={{ paddingLeft: depth * 12 }} className="px-1 py-0.5">
        <div className="flex items-center gap-1.5">
          {draft.kind === "folder" ? <FolderIcon /> : <span className="font-mono text-[10px] opacity-70">&lt;&gt;</span>}
          <input
            autoFocus
            value={draftName}
            onChange={(e) => {
              setDraftName(e.target.value);
              setDraftError("");
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") commitDraft();
              if (e.key === "Escape") cancelDraft();
            }}
            onBlur={commitDraft}
            placeholder={draft.kind === "folder" ? "folder name" : "name.tf"}
            aria-label={draft.kind === "folder" ? "New folder name" : "New file name"}
            className="min-w-0 flex-1 rounded border border-accent bg-canvas px-1.5 py-0.5 font-mono text-[11.5px] text-ink outline-none"
          />
        </div>
        {draftError && <p className="mt-0.5 text-[10.5px] text-caution">{draftError}</p>}
      </div>
    ) : null;

  const deleteButton = (path: string, kind: "file" | "folder") =>
    confirmDelete === path ? (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          onDelete(path, kind);
          setConfirmDelete(null);
        }}
        onBlur={() => setConfirmDelete(null)}
        className="rounded bg-red-500/10 px-1 text-[10px] font-semibold text-red-500"
      >
        Delete?
      </button>
    ) : (
      <IconButton title={`Delete ${path}`} onClick={() => setConfirmDelete(path)}>
        {TrashGlyph}
      </IconButton>
    );

  const render = (nodes: Node[], depth: number): React.ReactNode =>
    nodes.map((node) => {
      if (node.kind === "file") {
        const active = activeFile === node.path;
        return (
          <div
            key={node.path}
            style={{ paddingLeft: depth * 12 }}
            className={`group flex items-center rounded-lg border transition-all ${
              active
                ? "bg-[#F3F0FF] dark:bg-[#5C4EE5]/20 text-[#5C4EE5] dark:text-[#A78BFA] font-semibold border-purple-200/80 dark:border-purple-800/40 shadow-xs"
                : "text-ink-2 hover:text-ink hover:bg-surface/80 border-transparent font-medium"
            }`}
          >
            <button
              type="button"
              onClick={() => onSelect(node.path)}
              className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-[12px]"
              title={node.path}
            >
              <FileIcon name={node.name} />
              <span className="truncate">{node.name}</span>
            </button>
            <span className={`pr-1 ${confirmDelete === node.path ? "" : "hidden group-hover:flex group-focus-within:flex [@media(hover:none)]:flex"}`}>
              {deleteButton(node.path, "file")}
            </span>
          </div>
        );
      }
      const open = !collapsed[node.path];
      return (
        <div key={node.path} className="flex flex-col gap-0.5">
          <div
            style={{ paddingLeft: depth * 12 }}
            className={`group flex items-center rounded-lg ${
              activeFile.startsWith(`${node.path}/`) ? "text-[#5C4EE5] dark:text-[#A78BFA] font-semibold" : "text-ink-2 font-medium"
            } hover:bg-surface/80`}
          >
            <button
              type="button"
              onClick={() => setCollapsed((c) => ({ ...c, [node.path]: open }))}
              aria-expanded={open}
              className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left text-[12px]"
            >
              <svg className={`h-3 w-3 text-ink-3 transition-transform shrink-0 ${open ? "rotate-90" : ""}`} fill="none" stroke="currentColor" viewBox="0 0 20 20">
                <path d="M7 5l5 5-5 5" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              <FolderIcon />
              <span className="truncate">{node.name}</span>
            </button>
            <span className={`items-center gap-0.5 pr-1 ${confirmDelete === node.path ? "flex" : "hidden group-hover:flex group-focus-within:flex [@media(hover:none)]:flex"}`}>
              <IconButton title={`New file in ${node.path}`} onClick={() => startDraft(node.path, "file")}>{NewFileGlyph}</IconButton>
              <IconButton title={`New folder in ${node.path}`} onClick={() => startDraft(node.path, "folder")}>{NewFolderGlyph}</IconButton>
              {deleteButton(node.path, "folder")}
            </span>
          </div>
          {open && (
            <div className="flex flex-col gap-0.5">
              {draftRow(node.path, depth + 1)}
              {render(node.children, depth + 1)}
              {node.children.length === 0 && !(draft && draft.parent === node.path) && (
                <p style={{ paddingLeft: (depth + 1) * 12 + 8 }} className="py-0.5 text-[10.5px] italic text-ink-3">
                  empty
                </p>
              )}
            </div>
          )}
        </div>
      );
    });

  return (
    <div className="flex flex-col gap-0.5">
      <div className="mb-1 flex items-center justify-between px-1">
        <span className="text-[10.5px] font-semibold uppercase tracking-wider text-ink-3">Files</span>
        <span className="flex items-center gap-0.5">
          <IconButton title="New file" onClick={() => startDraft("", "file")}>{NewFileGlyph}</IconButton>
          <IconButton title="New folder" onClick={() => startDraft("", "folder")}>{NewFolderGlyph}</IconButton>
        </span>
      </div>
      {draftRow("", 0)}
      {render(tree, 0)}
    </div>
  );
}
