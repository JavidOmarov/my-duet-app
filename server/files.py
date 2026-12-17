"""Достаёт текст из файлов проекта и вложений: txt, md, csv, json, код, pdf, docx, xlsx."""
import base64
import json
import mimetypes
from pathlib import Path

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm",
    ".css", ".js", ".ts", ".tsx", ".jsx", ".py", ".sql", ".sh", ".bat", ".ps1", ".ini", ".toml",
    ".env.example", ".log", ".java", ".kt", ".go", ".rs", ".php", ".rb", ".c", ".h", ".cpp", ".cs",
    ".swift", ".vue", ".svelte",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def guess_mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def is_image(name: str) -> bool:
    return Path(name).suffix.lower() in IMAGE_EXT


def extract_text(path: Path, name: str, limit: int = 400_000) -> str:
    """Текст файла или пустая строка, если из него текст не достаётся."""
    ext = Path(name).suffix.lower()
    try:
        if ext in TEXT_EXT:
            data = path.read_bytes()[: limit * 4]
            for enc in ("utf-8", "cp1251", "latin-1"):
                try:
                    return data.decode(enc)[:limit]
                except UnicodeDecodeError:
                    continue
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            parts = []
            for i, page in enumerate(reader.pages):
                parts.append(f"[стр. {i + 1}]\n" + (page.extract_text() or ""))
                if sum(len(p) for p in parts) > limit:
                    break
            return "\n".join(parts)[:limit]
        if ext == ".docx":
            import docx

            d = docx.Document(str(path))
            lines = [p.text for p in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    lines.append(" | ".join(c.text for c in row.cells))
            return "\n".join(lines)[:limit]
        if ext in (".xlsx", ".xlsm"):
            import openpyxl

            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                out.append(f"## Лист: {ws.title}")
                for row in ws.iter_rows(values_only=True):
                    if any(v is not None for v in row):
                        out.append(" | ".join("" if v is None else str(v) for v in row))
                    if sum(len(x) for x in out) > limit:
                        break
            return "\n".join(out)[:limit]
        if ext == ".ipynb":
            nb = json.loads(path.read_text(encoding="utf-8"))
            return "\n\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))[:limit]
    except Exception as exc:  # битый файл не должен ронять чат
        return f"[не удалось прочитать файл: {exc}]"
    return ""


def image_data_url(path: Path, name: str) -> str:
    mime = guess_mime(name)
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def safe_name(name: str) -> str:
    name = Path(name or "file").name
    cleaned = "".join(ch if ch.isalnum() or ch in "._- ()" else "_" for ch in name).strip() or "file"
    return cleaned[:150]
