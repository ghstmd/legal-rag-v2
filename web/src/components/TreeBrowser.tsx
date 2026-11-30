import { useEffect, useState } from "react";
import { api } from "../api";
import type { Panel, TreeNode } from "../types";

const LABEL: Record<TreeNode["loai"], string> = {
  chu_de: "Chủ đề",
  de_muc: "Đề mục",
  chuong: "Chương",
  dieu: "Điều",
};

function Node({ node, onOpen }: { node: TreeNode; onOpen: (p: Panel) => void }) {
  const [open, setOpen] = useState(false);
  const [kids, setKids] = useState<TreeNode[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (open && kids === null) {
      api.tree(node.id).then((r) => setKids(r.con)).catch((e: Error) => setErr(e.message));
    }
  }, [open, kids, node.id]);

  if (node.loai === "dieu") {
    return (
      <li>
        <button className="tree-leaf" onClick={() => onOpen({ kind: "dieu", id: node.id })} title={node.ten}>
          {node.ten}
        </button>
      </li>
    );
  }
  return (
    <li>
      <button
        className="tree-branch"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        title={node.tom_tat ?? `${LABEL[node.loai]}: ${node.ten}`}
      >
        <span className="caret">{open ? "▾" : "▸"}</span>
        <span>{node.ten}</span>
        {node.so_con ? <span className="count">{node.so_con}</span> : null}
      </button>
      {open && (
        <ul className="tree">
          {err && <li className="muted">Lỗi: {err}</li>}
          {kids === null && !err && <li className="muted">Đang tải…</li>}
          {kids?.map((k) => <Node key={k.id} node={k} onOpen={onOpen} />)}
        </ul>
      )}
    </li>
  );
}

export default function TreeBrowser({ onOpen }: { onOpen: (p: Panel) => void }) {
  const [roots, setRoots] = useState<TreeNode[]>([]);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.tree("goc").then((r) => setRoots(r.con)).catch((e: Error) => setErr(e.message));
  }, []);
  return (
    <nav aria-label="Cây pháp điển">
      <h2 className="side-title">Bộ pháp điển</h2>
      {err && <p className="muted">Không tải được cây: {err}</p>}
      <ul className="tree root">
        {roots.map((r) => (
          <Node key={r.id} node={r} onOpen={onOpen} />
        ))}
      </ul>
    </nav>
  );
}
