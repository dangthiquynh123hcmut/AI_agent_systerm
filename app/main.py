from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import db, pipeline, storage


@asynccontextmanager
async def lifespan(_):
    db.init()
    storage.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="Document upload flows (Docling + Postgres)", lifespan=lifespan)
storage.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/files", StaticFiles(directory=storage.STORAGE_DIR), name="files")  # xem ảnh đã cắt


class Pattern(BaseModel):
    regex: str            # group 1 = số thứ tự, vd: "^(\\d+)\\)"
    level: int | None = None


class RebuildReq(BaseModel):
    extra_patterns: list[Pattern] = []
    force: bool = False   # True = review thủ công đã OK, bỏ qua lỗi để chunk luôn


class ConfirmReq(BaseModel):
    standard: str | None = None       # để trống = giữ kết quả LLM
    project_type: str | None = None
    summary: str | None = None


class SearchReq(BaseModel):
    query: str
    doc_type: Literal["standard", "sample"] | None = None
    top_k: int = 5


async def _read_pdf(file: UploadFile) -> bytes:
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Chỉ nhận file PDF")
    return await file.read()


def _run(fn, *args):
    try:
        return fn(*args)
    except pipeline.NotFound as e:
        raise HTTPException(404, str(e))


@app.get("/health")
def health():
    with db.connect() as c:
        c.execute("SELECT 1")
    return {"ok": True}


# ---------- Standard ----------
@app.post("/standard/upload")
async def standard_upload(file: UploadFile = File(...)):
    data = await _read_pdf(file)
    return await run_in_threadpool(_run, pipeline.standard_upload, data, file.filename)


@app.post("/standard/{doc_id}/rebuild")
def standard_rebuild(doc_id: int, req: RebuildReq):
    return _run(pipeline.standard_build, doc_id, [p.model_dump() for p in req.extra_patterns], req.force)


# ---------- Sample ----------
@app.post("/sample/upload")
async def sample_upload(file: UploadFile = File(...)):
    data = await _read_pdf(file)
    return await run_in_threadpool(_run, pipeline.sample_upload, data, file.filename)


@app.post("/sample/{doc_id}/confirm")
def sample_confirm(doc_id: int, req: ConfirmReq):
    return _run(pipeline.sample_confirm, doc_id, req.model_dump())


# ---------- Xem dữ liệu ----------
@app.get("/documents")
def list_documents():
    with db.connect() as c:
        return c.execute(
            "SELECT id, doc_type, filename, status, page_count, classification, summary, created_at "
            "FROM documents ORDER BY id DESC").fetchall()


@app.get("/documents/{doc_id}")
def get_document(doc_id: int):
    with db.connect() as c:
        d = c.execute("SELECT id, doc_type, filename, file_hash, s3_uri, status, page_count, "
                      "classification, summary, validation, created_at FROM documents WHERE id=%s",
                      (doc_id,)).fetchone()
    if not d:
        raise HTTPException(404)
    return d


@app.get("/documents/{doc_id}/markdown", response_class=PlainTextResponse)
def get_markdown(doc_id: int):
    with db.connect() as c:
        d = c.execute("SELECT markdown FROM documents WHERE id=%s", (doc_id,)).fetchone()
    if not d:
        raise HTTPException(404)
    return d["markdown"] or ""


@app.get("/documents/{doc_id}/tree")
def get_tree(doc_id: int):
    with db.connect() as c:
        return c.execute("SELECT path, title, level, breadcrumb, page_start, page_end, is_leaf "
                         "FROM tree_nodes WHERE document_id=%s ORDER BY id", (doc_id,)).fetchall()


@app.get("/documents/{doc_id}/chunks")
def get_chunks(doc_id: int):
    with db.connect() as c:
        return c.execute("SELECT id, node_path, title, breadcrumb, page_start, page_end, token_count, "
                         "summary, reusable_patterns, content_md FROM chunks "
                         "WHERE document_id=%s ORDER BY id", (doc_id,)).fetchall()


@app.get("/documents/{doc_id}/images")
def get_images(doc_id: int):
    with db.connect() as c:
        rows = c.execute("SELECT image_id, page, bbox, s3_uri, caption, description FROM images "
                         "WHERE document_id=%s ORDER BY id", (doc_id,)).fetchall()
    for r in rows:
        if r["s3_uri"]:
            r["url"] = "/files/" + r["s3_uri"].removeprefix(storage.PREFIX)
    return rows


@app.delete("/documents/{doc_id}")
def delete_document(doc_id: int):
    with db.connect() as c:
        c.execute("DELETE FROM documents WHERE id=%s", (doc_id,))
    return {"deleted": doc_id}


@app.post("/search")
def search(req: SearchReq):
    return pipeline.search(req.query, req.doc_type, req.top_k)
