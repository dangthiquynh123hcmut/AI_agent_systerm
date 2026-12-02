# Upload flows: Standard & Sample (FastAPI + Docling + PostgreSQL/pgvector)

Code tối giản để test 2 luồng trong `standard-upload-flow.drawio` và `sample-upload-flow.drawio`.

## Chạy

```bash
cp .env.example .env          # mặc định LLM_PROVIDER=fake (không cần API key)
docker compose up --build
```

Swagger: http://localhost:8000/docs
Request upload đầu tiên sẽ chậm vì Docling tải model (đã cache vào volume `hf-cache`).

## Cấu trúc

| File | Vai trò |
|---|---|
| `app/main.py` | Các endpoint FastAPI |
| `app/pipeline.py` | 2 luồng: `standard_upload/standard_build`, `sample_upload/sample_confirm` |
| `app/parser.py` | Check cần OCR (pypdfium2), Docling convert, cắt ảnh, gọi LLM Vision |
| `app/tree.py` | Build cây theo numbering, kiểm tra cấu trúc, tách chunk (node lá / chapter) |
| `app/llm.py` | Vision, phân loại dự án, tóm tắt chapter, embedding (`fake` hoặc `openai`) |
| `app/storage.py` | "S3" giả lập bằng thư mục local (thay bằng boto3 khi dùng S3/MinIO thật) |
| `app/db.py` | Schema Postgres + pgvector |

## Luồng Standard

```bash
curl -F file=@tieu_chuan.pdf localhost:8000/standard/upload
```
1. Hash file → trùng thì trả `skipped`.
2. Đăng ký tài liệu, lưu PDF gốc → check OCR (scan → `ocr_pending`, PaddleOCR làm sau).
3. Docling → block (heading/text/table/picture), ảnh được cắt lưu `images/`, mô tả bằng LLM Vision (kèm caption + đoạn văn xung quanh).
4. Build cây theo numbering (`第N章`, `第N節`, `1.2.3`, `Chương N`…) → node có `path`, `breadcrumb`, `page_start/end`.
5. Kiểm tra bằng code: số thứ tự liên tục, độ phủ trang, số bảng/ảnh.
   - Lỗi → `status=needs_review` (xem `validation.errors`). Sửa numbering rule rồi build lại:
     ```bash
     curl -X POST localhost:8000/standard/1/rebuild -H 'Content-Type: application/json' \
       -d '{"extra_patterns":[{"regex":"^\\((\\d+)\\)","level":4}]}'
     # hoặc đã review thủ công OK:
     curl -X POST localhost:8000/standard/1/rebuild -H 'Content-Type: application/json' -d '{"force":true}'
     ```
6. Chunk theo node lá → embedding → bảng `chunks`.

## Luồng Sample

```bash
curl -F file=@ke_hoach_cu.pdf localhost:8000/sample/upload
# -> status=awaiting_confirmation + classification {standard, project_type, summary}
curl -X POST localhost:8000/sample/2/confirm -H 'Content-Type: application/json' -d '{}'                         # Đúng
curl -X POST localhost:8000/sample/2/confirm -H 'Content-Type: application/json' -d '{"project_type":"bridge"}'  # Sai -> sửa
```
Sau confirm: tách chapter (heading cấp cao nhất) → LLM tóm tắt `summary` + `reusable_patterns` → chỉ embed 2 trường này (không embed toàn văn) → 1 chapter = 1 chunk.
Metadata ảnh (doc_id, page, bbox, s3_uri, mô tả) lưu ở bảng `images`; tóm tắt dự án lưu ở `documents.summary`.

## Xem kết quả

```
GET  /documents                 GET /documents/{id}
GET  /documents/{id}/markdown   GET /documents/{id}/tree
GET  /documents/{id}/chunks     GET /documents/{id}/images   (ảnh xem ở /files/...)
POST /search  {"query": "...", "doc_type": "standard", "top_k": 5}
DELETE /documents/{id}
```

## Dùng LLM thật

Trong `.env`: `LLM_PROVIDER=openai`, `OPENAI_API_KEY=...` rồi `docker compose up -d`.
Nếu đổi `EMBED_DIM` thì phải xoá DB cũ (`docker compose down -v`) vì cột `vector(dim)` cố định.

## Giới hạn (cố ý, vì là bản test)
- PaddleOCR chưa có: PDF scan chỉ dừng ở `ocr_pending`.
- Xử lý đồng bộ trong request (không có queue); file lớn sẽ chờ lâu.
- Node lá quá dài không bị cắt nhỏ thêm.
- Embedding `fake` là hash ký tự, chỉ để luồng chạy được, không có ý nghĩa ngữ nghĩa.
