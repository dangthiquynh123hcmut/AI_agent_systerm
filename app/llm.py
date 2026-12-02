"""Các bước LLM trong 2 luồng (khối màu vàng trên diagram).

LLM_PROVIDER=fake   -> không gọi API, trả kết quả giả lập để test luồng end-to-end.
LLM_PROVIDER=openai -> gọi OpenAI (cần OPENAI_API_KEY).
"""
import base64
import hashlib
import io
import json
import math
import os
import re

PROVIDER = os.getenv("LLM_PROVIDER", "fake")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
EMBED_DIM = int(os.getenv("EMBED_DIM", "1536"))

_client = None


def _openai():
    global _client
    if _client is None:
        from openai import OpenAI
        _client = OpenAI()
    return _client


def _chat_json(prompt: str) -> dict:
    r = _openai().chat.completions.create(
        model=LLM_MODEL,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": prompt}],
    )
    return json.loads(r.choices[0].message.content)


def count_tokens(text: str) -> int:
    """Ước lượng thô: ~4 ký tự ASCII = 1 token, ký tự CJK/có dấu ~1 token."""
    ascii_n = sum(1 for ch in text if ord(ch) < 128)
    return ascii_n // 4 + (len(text) - ascii_n)


# ---------- LLM Vision: mô tả ảnh ----------
def describe_image(pil_image, caption: str = "", context: str = "") -> str:
    if PROVIDER != "openai":
        return f"[fake] Ảnh {pil_image.width}x{pil_image.height}px. Caption: {caption or '(không có)'}"
    buf = io.BytesIO()
    pil_image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    prompt = (
        "Mô tả ngắn gọn, chính xác nội dung bức ảnh trong tài liệu kỹ thuật xây dựng "
        "(bản vẽ, sơ đồ, bảng, ảnh hiện trường...). Trả lời bằng tiếng Việt.\n"
        f"Caption: {caption}\nĐoạn văn xung quanh: {context[:1000]}"
    )
    r = _openai().chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]}],
    )
    return r.choices[0].message.content.strip()


# ---------- Sample: phân loại dự án ----------
def classify_project(head_md: str) -> dict:
    """Đọc trang bìa + mục lục -> {standard, project_type, summary}."""
    if PROVIDER != "openai":
        standard = "tokyo" if re.search(r"東京|Tokyo|tokyo", head_md) else "unknown"
        types = {"橋": "bridge", "道路": "road", "トンネル": "tunnel", "河川": "river", "建築": "building"}
        project_type = next((v for k, v in types.items() if k in head_md), "unknown")
        return {"standard": standard, "project_type": project_type,
                "summary": "[fake] " + re.sub(r"\s+", " ", head_md)[:300]}
    return _chat_json(
        "Đây là phần đầu (trang bìa, mục lục) của một kế hoạch thi công dự án cũ.\n"
        "Trả về JSON: {\"standard\": tiêu chuẩn áp dụng (vd: tokyo), "
        "\"project_type\": loại công trình, "
        "\"summary\": tóm tắt 3-5 câu ý nghĩa/phạm vi dự án để LLM định tuyến}.\n\n"
        + head_md[:8000]
    )


# ---------- Sample: tóm tắt chapter ----------
def summarize_chapter(title: str, content_md: str) -> dict:
    if PROVIDER != "openai":
        text = re.sub(r"\s+", " ", content_md)
        return {"summary": f"[fake] {title}: {text[:200]}",
                "reusable_patterns": "[fake] " + text[200:400]}
    return _chat_json(
        "Đây là 1 chương trong kế hoạch thi công của dự án cũ. Trả về JSON: "
        "{\"summary\": tóm tắt nội dung chương, "
        "\"reusable_patterns\": các mẫu câu/cấu trúc/cách trình bày có thể tái sử dụng cho dự án mới}.\n\n"
        f"# {title}\n{content_md[:20000]}"
    )


# ---------- Embedding ----------
def embed(text: str) -> list[float]:
    text = text[:20000]
    if PROVIDER != "openai":
        # hashed char-bigram: không có ý nghĩa ngữ nghĩa thật, nhưng đủ để search test chạy được
        v = [0.0] * EMBED_DIM
        t = re.sub(r"\s+", " ", text.lower())
        for i in range(len(t) - 1):
            h = int(hashlib.md5(t[i:i + 2].encode()).hexdigest(), 16)
            v[h % EMBED_DIM] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]
    r = _openai().embeddings.create(model=EMBED_MODEL, input=text, dimensions=EMBED_DIM)
    return r.data[0].embedding
