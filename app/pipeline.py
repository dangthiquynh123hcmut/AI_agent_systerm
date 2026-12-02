"""2 luồng theo diagram: standard-upload-flow và sample-upload-flow."""
import hashlib

from . import db, llm, parser, storage, tree
from .db import Jsonb


class NotFound(Exception):
    pass


# ======================= phần chung =======================
def ingest(data: bytes, filename: str, doc_type: str) -> dict:
    """Lưu PDF gốc -> check trùng file_hash -> check OCR -> Docling -> Markdown hoàn chỉnh."""
    file_hash = hashlib.sha256(data).hexdigest()
    with db.connect() as c:
        dup = c.execute("SELECT id, doc_type, status FROM documents WHERE file_hash=%s",
                        (file_hash,)).fetchone()
        if dup:
            return {"skipped": True, "reason": "file_hash đã tồn tại", "document_id": dup["id"],
                    "doc_type": dup["doc_type"], "status": dup["status"]}

        # Đăng ký tài liệu + lưu metadata, PDF gốc lên "S3"
        uri = storage.put(f"originals/{file_hash}.pdf", data)
        doc_id = c.execute(
            "INSERT INTO documents (doc_type, filename, file_hash, s3_uri, status) "
            "VALUES (%s,%s,%s,%s,'registered') RETURNING id",
            (doc_type, filename, file_hash, uri),
        ).fetchone()["id"]

    pdf_path = str(storage.path(uri))
    if parser.needs_ocr(pdf_path):
        _set(doc_id, status="ocr_pending")  # nhánh PaddleOCR: làm sau
        return {"document_id": doc_id, "status": "ocr_pending",
                "message": "PDF scan, cần OCR (PaddleOCR – chưa triển khai)"}

    blocks, stats = parser.parse_pdf(pdf_path, doc_id)
    with db.connect() as c:
        for b in blocks:
            if b["type"] == "picture":
                c.execute(
                    "INSERT INTO images (document_id, image_id, page, bbox, s3_uri, caption, description) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (doc_id, b["image_id"], b["page"], Jsonb(b["bbox"]), b["s3_uri"],
                     b["caption"], b["description"]),
                )
    _set(doc_id, status="parsed", page_count=stats["pages"],
         markdown=tree.render_markdown(blocks), blocks=Jsonb({"blocks": blocks, "stats": stats}))
    return {"document_id": doc_id, "status": "parsed", "stats": stats}


def _set(doc_id: int, **fields):
    cols = ", ".join(f"{k}=%s" for k in fields)
    with db.connect() as c:
        c.execute(f"UPDATE documents SET {cols} WHERE id=%s", (*fields.values(), doc_id))


def _load(doc_id: int, doc_type: str) -> dict:
    with db.connect() as c:
        d = c.execute("SELECT * FROM documents WHERE id=%s AND doc_type=%s",
                      (doc_id, doc_type)).fetchone()
    if not d:
        raise NotFound(f"Không tìm thấy {doc_type} document {doc_id}")
    return d


def _save_tree(doc_id: int, root: tree.Node):
    with db.connect() as c:
        c.execute("DELETE FROM tree_nodes WHERE document_id=%s", (doc_id,))
        for r in tree.tree_rows(root):
            c.execute(
                "INSERT INTO tree_nodes (document_id, path, title, level, breadcrumb, page_start, page_end, is_leaf) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (doc_id, r["path"], r["title"], r["level"], r["breadcrumb"],
                 r["page_start"], r["page_end"], r["is_leaf"]),
            )


def _save_chunks(doc_id: int, chunks: list[dict]):
    with db.connect() as c:
        c.execute("DELETE FROM chunks WHERE document_id=%s", (doc_id,))
        for ch in chunks:
            c.execute(
                "INSERT INTO chunks (document_id, node_path, title, breadcrumb, page_start, page_end, "
                "content_md, token_count, summary, reusable_patterns, embedding) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)",
                (doc_id, ch["node_path"], ch["title"], ch["breadcrumb"], ch["page_start"],
                 ch["page_end"], ch["content_md"], llm.count_tokens(ch["content_md"]),
                 ch.get("summary"), ch.get("reusable_patterns"), db.vec(ch["embedding"])),
            )


# ======================= STANDARD =======================
def standard_upload(data: bytes, filename: str) -> dict:
    res = ingest(data, filename, "standard")
    if res.get("skipped") or res["status"] != "parsed":
        return res
    return standard_build(res["document_id"])


def standard_build(doc_id: int, extra_patterns=None, force: bool = False) -> dict:
    """Build cây -> kiểm tra -> (lỗi: needs_review) -> chunk node lá -> embedding -> DB.
    Gọi lại với extra_patterns (sửa numbering rule) hoặc force=True sau khi review thủ công."""
    d = _load(doc_id, "standard")
    if not d["blocks"]:
        raise NotFound("Tài liệu chưa được parse")
    blocks, stats = d["blocks"]["blocks"], d["blocks"]["stats"]

    root = tree.build_tree(blocks, extra_patterns)
    check = tree.validate(root, blocks, stats)
    _save_tree(doc_id, root)

    if check["errors"] and not force:
        _set(doc_id, status="needs_review", validation=Jsonb(check))
        return {"document_id": doc_id, "status": "needs_review", "validation": check}

    chunks = tree.leaf_chunks(root)
    for ch in chunks:
        ch["embedding"] = llm.embed(f"{ch['breadcrumb']}\n\n{ch['content_md']}")
    _save_chunks(doc_id, chunks)
    _set(doc_id, status="done", validation=Jsonb(check))
    return {"document_id": doc_id, "status": "done", "chunks": len(chunks), "validation": check}


# ======================= SAMPLE =======================
def sample_upload(data: bytes, filename: str) -> dict:
    res = ingest(data, filename, "sample")
    if res.get("skipped") or res["status"] != "parsed":
        return res
    doc_id = res["document_id"]
    d = _load(doc_id, "sample")
    cls = llm.classify_project(d["markdown"][:8000])  # trang bìa + mục lục
    _set(doc_id, status="awaiting_confirmation", summary=cls.get("summary"),
         classification=Jsonb({k: cls.get(k) for k in ("standard", "project_type")}))
    return {"document_id": doc_id, "status": "awaiting_confirmation", "classification": cls,
            "next": f"POST /sample/{doc_id}/confirm để xác nhận / sửa phân loại"}


def sample_confirm(doc_id: int, overrides: dict) -> dict:
    """Người dùng xác nhận (hoặc sửa) phân loại -> tách chapter -> summary + patterns -> embed -> DB."""
    d = _load(doc_id, "sample")
    if d["status"] not in ("awaiting_confirmation", "done"):
        raise NotFound(f"Trạng thái hiện tại '{d['status']}' không confirm được")

    cls = dict(d["classification"] or {})
    cls.update({k: v for k, v in overrides.items() if k in ("standard", "project_type") and v})
    summary = overrides.get("summary") or d["summary"]

    root = tree.build_tree(d["blocks"]["blocks"])
    _save_tree(doc_id, root)
    chapters = tree.chapter_chunks(root)
    for ch in chapters:
        s = llm.summarize_chapter(ch["title"], ch["content_md"])
        ch["summary"], ch["reusable_patterns"] = s.get("summary"), s.get("reusable_patterns")
        # không embed toàn văn: chỉ summary + reusable_patterns
        ch["embedding"] = llm.embed(f"{ch['title']}\n{ch['summary']}\n{ch['reusable_patterns']}")
    _save_chunks(doc_id, chapters)
    _set(doc_id, status="done", classification=Jsonb(cls), summary=summary)
    return {"document_id": doc_id, "status": "done", "classification": cls,
            "chapters": [{"path": c["node_path"], "title": c["title"],
                          "pages": [c["page_start"], c["page_end"]]} for c in chapters]}


# ======================= SEARCH (để test) =======================
def search(query: str, doc_type: str | None, top_k: int) -> list[dict]:
    q = db.vec(llm.embed(query))
    sql = ("SELECT c.id, c.document_id, d.doc_type, d.filename, c.node_path, c.breadcrumb, "
           "c.page_start, c.page_end, c.summary, left(c.content_md, 500) AS preview, "
           "1 - (c.embedding <=> %s::vector) AS score "
           "FROM chunks c JOIN documents d ON d.id = c.document_id ")
    params: list = [q]
    if doc_type:
        sql += "WHERE d.doc_type = %s "
        params.append(doc_type)
    sql += "ORDER BY c.embedding <=> %s::vector LIMIT %s"
    params += [q, top_k]
    with db.connect() as c:
        return c.execute(sql, params).fetchall()
