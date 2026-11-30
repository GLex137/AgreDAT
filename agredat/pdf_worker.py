"""Bounded, isolated PDF text extraction. No file paths, URLs or model calls."""

import io
import json
import logging
import sys

MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 200000


def main():
    logging.disable(logging.CRITICAL)
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    from pypdf import PdfReader, __version__

    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    if not data.startswith(b"%PDF-") or len(data) > MAX_BYTES:
        return {"error": "pdf_invalid"}
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted:
        return {"error": "pdf_encrypted"}
    if not 1 <= len(reader.pages) <= 100:
        return {"error": "pdf_pages"}
    text, pages = "", []
    for number, page in enumerate(reader.pages, 1):
        contents = page.get_contents()
        if contents is not None and len(contents.get_data()) > 2 * 1024 * 1024:
            return {"error": "pdf_resource"}
        extracted = page.extract_text() or ""
        if number > 1:
            text += "\n\n"
        start = len(text)
        text += extracted
        if len(text) > MAX_TEXT:
            return {"error": "pdf_text_size"}
        pages.append([number, start, len(text)])
    if not text.strip():
        return {"error": "pdf_no_text"}
    return {"text": text, "pages": pages, "extractor": "pdf-text-v1/pypdf-" + __version__}


if __name__ == "__main__":
    try:
        result = main()
    except MemoryError:
        result = {"error": "pdf_resource"}
    except Exception:
        result = {"error": "pdf_invalid"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
