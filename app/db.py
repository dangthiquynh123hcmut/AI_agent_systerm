import os
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://app:app@localhost:5432/docs")
EMBED_DIM = int(os.getenv("EMBED_DIM", "1536"))

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS documents (
    id             SERIAL PRIMARY KEY,
    doc_type       TEXT NOT NULL,              -- standard | sample
    filename       TEXT NOT NULL,
    file_hash      TEXT NOT NULL UNIQUE,
    s3_uri         TEXT,
    status         TEXT NOT NULL,              -- registered | ocr_pending | parsed | needs_review | awaiting_confirmation | done
    page_count     INT,
    markdown       TEXT,
    blocks         JSONB,                      -- kết quả docling đã chuẩn hoá, dùng để build lại cây
    classification JSONB,                      -- sample: standard, project_type
    summary        TEXT,                       -- sample: tóm tắt dự án (giúp LLM định tuyến)
    validation     JSONB,                      -- standard: errors / warnings / stats
    created_at     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS images (
    id          SERIAL PRIMARY KEY,
    document_id INT REFERENCES documents(id) ON DELETE CASCADE,
    image_id    TEXT,
    page        INT,
    bbox        JSONB,
    s3_uri      TEXT,
    caption     TEXT,
    description TEXT
);

CREATE TABLE IF NOT EXISTS tree_nodes (
    id          SERIAL PRIMARY KEY,
    document_id INT REFERENCES documents(id) ON DELETE CASCADE,
    path        TEXT,
    title       TEXT,
    level       INT,
    breadcrumb  TEXT,
    page_start  INT,
    page_end    INT,
    is_leaf     BOOLEAN
);

CREATE TABLE IF NOT EXISTS chunks (
    id                SERIAL PRIMARY KEY,
    document_id       INT REFERENCES documents(id) ON DELETE CASCADE,
    node_path         TEXT,
    title             TEXT,
    breadcrumb        TEXT,
    page_start        INT,
    page_end          INT,
    content_md        TEXT,
    token_count       INT,
    summary           TEXT,                    -- sample
    reusable_patterns TEXT,                    -- sample
    embedding         vector({dim})
);
"""


def connect():
    return psycopg.connect(DATABASE_URL, autocommit=True, row_factory=dict_row)


def init(retries: int = 30):
    for i in range(retries):
        try:
            with connect() as c:
                c.execute(SCHEMA.replace("{dim}", str(EMBED_DIM)))
            return
        except psycopg.OperationalError:
            if i == retries - 1:
                raise
            time.sleep(1)


def vec(v: list[float]) -> str:
    """list[float] -> literal pgvector, dùng kèm ::vector trong SQL."""
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


__all__ = ["connect", "init", "vec", "Jsonb"]
