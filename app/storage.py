"""Lưu file kiểu S3 nhưng ghi ra thư mục local (đủ để test).
Muốn dùng S3/MinIO thật thì chỉ cần thay 2 hàm put() và path() bằng boto3."""
import os
from pathlib import Path

STORAGE_DIR = Path(os.getenv("STORAGE_DIR", "./data/storage"))
PREFIX = "s3://local/"


def put(key: str, data: bytes) -> str:
    p = STORAGE_DIR / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return PREFIX + key


def path(uri: str) -> Path:
    return STORAGE_DIR / uri.removeprefix(PREFIX)
