"""Build cây phân cấp từ block, kiểm tra cấu trúc, render markdown, sinh chunk.
Không phụ thuộc docling/DB -> test độc lập được."""
import re
import unicodedata
from dataclasses import dataclass, field

# (regex, level). Group 1 là số thứ tự. level=None -> level = độ sâu của số dạng 1.2.3
DEFAULT_PATTERNS: list[tuple[str, int | None]] = [
    (r"^第\s*(\d+)\s*[章編]", 1),
    (r"^第\s*(\d+)\s*節", 2),
    (r"^第\s*(\d+)\s*項", 3),
    (r"^(?:Chương|CHƯƠNG|Chapter|CHAPTER)\s+(\d+)", 1),
    (r"^(\d{1,3}(?:\.\d{1,3})*)\.?(?![\d.])", None),
]


@dataclass
class Node:
    title: str
    level: int
    number: list[int] | None = None
    heading_page: int | None = None
    blocks: list[dict] = field(default_factory=list)
    children: list["Node"] = field(default_factory=list)
    path: str = ""
    breadcrumb: str = ""

    def pages(self) -> list[int]:
        ps = [b["page"] for b in self.blocks if b.get("page")]
        if self.heading_page:
            ps.append(self.heading_page)
        for c in self.children:
            ps.extend(c.pages())
        return ps

    @property
    def page_start(self):
        ps = self.pages()
        return min(ps) if ps else None

    @property
    def page_end(self):
        ps = self.pages()
        return max(ps) if ps else None


def _compile(extra):
    pats = [(p["regex"], p.get("level")) for p in (extra or [])] + DEFAULT_PATTERNS
    return [(re.compile(r), lvl) for r, lvl in pats]


def detect_heading(text: str, patterns) -> tuple[int | None, list[int] | None]:
    t = unicodedata.normalize("NFKC", text).lstrip("# ").strip()
    for rx, lvl in patterns:
        m = rx.match(t)
        if m:
            nums = [int(x) for x in m.group(1).split(".")]
            return (lvl or len(nums)), nums
    return None, None


def build_tree(blocks: list[dict], extra_patterns=None) -> Node:
    patterns = _compile(extra_patterns)
    root = Node("ROOT", 0)
    stack = [root]
    last_numbered_level = 0
    for b in blocks:
        if b["type"] != "heading":
            stack[-1].blocks.append(b)
            continue
        level, num = detect_heading(b["text"], patterns)
        if level is None:
            # heading không đánh số -> coi là con của heading có số gần nhất
            level = last_numbered_level + 1
        else:
            last_numbered_level = level
        while stack[-1].level >= level:
            stack.pop()
        node = Node(b["text"], level, num, b.get("page"))
        stack[-1].children.append(node)
        stack.append(node)
    _assign_paths(root)
    return root


def _assign_paths(node: Node):
    for i, c in enumerate(node.children, 1):
        # dùng số thứ tự của tài liệu nếu có, heading không đánh số -> "u<vị trí>"
        seg = str(c.number[-1]) if c.number else f"u{i}"
        c.path = f"{node.path}.{seg}" if node.path else seg
        c.breadcrumb = f"{node.breadcrumb} > {c.title}" if node.breadcrumb else c.title
        _assign_paths(c)


def walk(node: Node):
    for c in node.children:
        yield c
        yield from walk(c)


# ---------- markdown ----------
def block_md(b: dict) -> str:
    if b["type"] == "heading":
        return "#" * min(b.get("level", 1) + 1, 6) + " " + b["text"]
    if b["type"] == "picture":
        return f"![{b.get('caption') or b['image_id']}]({b.get('s3_uri')})\n> Mô tả ảnh (trang {b.get('page')}): {b.get('description')}"
    return b["text"]


def render_markdown(blocks: list[dict]) -> str:
    return "\n\n".join(block_md(b) for b in blocks)


def node_markdown(node: Node, with_children: bool = True) -> str:
    parts = []
    if node.level > 0:
        parts.append("#" * min(node.level + 1, 6) + " " + node.title)
    parts += [block_md(b) for b in node.blocks]
    if with_children:
        parts += [node_markdown(c) for c in node.children]
    return "\n\n".join(p for p in parts if p)


# ---------- kiểm tra bằng code ----------
def validate(root: Node, blocks: list[dict], stats: dict) -> dict:
    errors, warnings = [], []

    headings = list(walk(root))
    if not headings:
        errors.append("Không phát hiện heading nào")

    # 1. Số thứ tự liên tục giữa các node anh em
    for parent in [root, *headings]:
        nums = [c.number[-1] for c in parent.children if c.number]
        if nums and nums[0] != 1:
            errors.append(f"'{parent.title}': số thứ tự con bắt đầu từ {nums[0]} (kỳ vọng 1)")
        for a, b in zip(nums, nums[1:]):
            if b != a + 1:
                errors.append(f"'{parent.title}': số thứ tự nhảy từ {a} sang {b}")

    # 2. Độ phủ trang
    total = stats.get("pages") or 0
    covered = {b["page"] for b in blocks if b.get("page")}
    missing = sorted(set(range(1, total + 1)) - covered)
    coverage = (total - len(missing)) / total if total else 0
    if coverage < 0.9:
        errors.append(f"Độ phủ trang thấp: {coverage:.0%}, thiếu trang {missing[:30]}")
    elif missing:
        warnings.append(f"Trang không có nội dung (có thể là trang trắng): {missing}")

    # 3. Số bảng / số ảnh phát hiện so với số đã đưa vào cây
    n_tables = sum(1 for b in blocks if b["type"] == "table")
    n_pics = sum(1 for b in blocks if b["type"] == "picture")
    if n_tables != stats.get("tables", n_tables):
        errors.append(f"Số bảng docling phát hiện {stats['tables']} ≠ số bảng trong cây {n_tables}")
    if n_pics != stats.get("pictures", n_pics):
        errors.append(f"Số ảnh docling phát hiện {stats['pictures']} ≠ số ảnh trong cây {n_pics}")

    return {"errors": errors, "warnings": warnings,
            "stats": {**stats, "headings": len(headings), "coverage": round(coverage, 3),
                      "tables_in_tree": n_tables, "pictures_in_tree": n_pics}}


# ---------- chunk ----------
def _chunk(node: Node, content: str, path=None, title=None, own_only=False) -> dict:
    if own_only:  # chỉ tính trang của block riêng node (không tính node con)
        ps = [b["page"] for b in node.blocks if b.get("page")] + ([node.heading_page] if node.heading_page else [])
        start, end = (min(ps), max(ps)) if ps else (None, None)
    else:
        start, end = node.page_start, node.page_end
    return {"node_path": path or node.path, "title": title or node.title,
            "breadcrumb": node.breadcrumb or title, "page_start": start,
            "page_end": end, "content_md": content}


def leaf_chunks(root: Node) -> list[dict]:
    """Standard: 1 node lá = 1 chunk. Node cha có đoạn dẫn riêng cũng thành 1 chunk để không mất nội dung."""
    out = []
    if root.blocks:
        out.append(_chunk(root, node_markdown(root, False), "0", "(Phần mở đầu)", own_only=True))
    for n in walk(root):
        if not n.children:
            out.append(_chunk(n, node_markdown(n)))
        elif n.blocks:
            out.append(_chunk(n, node_markdown(n, with_children=False), own_only=True))
    return out


def chapter_chunks(root: Node) -> list[dict]:
    """Sample: 1 chapter (heading cấp cao nhất) = 1 chunk, gồm toàn bộ nội dung con."""
    out = []
    if root.blocks:
        out.append(_chunk(root, node_markdown(root, False), "0", "(Phần mở đầu)", own_only=True))
    for c in root.children:
        out.append(_chunk(c, node_markdown(c)))
    return out


def tree_rows(root: Node) -> list[dict]:
    return [{"path": n.path, "title": n.title, "level": n.level, "breadcrumb": n.breadcrumb,
             "page_start": n.page_start, "page_end": n.page_end, "is_leaf": not n.children}
            for n in walk(root)]
