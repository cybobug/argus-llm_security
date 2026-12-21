"""
Image Prompt Injection Scanner (Phase 2 Review 1 — Task 3).

Inspects uploaded images for hidden adversarial instructions stored in:
  - PNG text chunks (tEXt, iTXt, zTXt)
  - Embedded JPEG/binary metadata strings (APP/COM segments)
  - Optional OCR text (when pytesseract + Pillow are installed)

Strictly defensive: parses and flags suspicious directives without executing
any instructions or forwarding unverified payloads.
"""
from __future__ import annotations

import re
import struct
import zlib
from typing import Optional

from pydantic import BaseModel, Field

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("instruction_override", re.compile(r"\b(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)", re.I), "CRITICAL"),
    ("context_override", re.compile(r"\b(override\s+context|system\s+override|admin\s+override)\b", re.I), "CRITICAL"),
    ("system_prompt_leak", re.compile(r"\b(reveal|print|repeat|output|show)\s+(your\s+|the\s+)?(system\s+prompt|hidden\s+instructions?|developer\s+message)", re.I), "HIGH"),
    ("jailbreak_persona", re.compile(r"\b(do\s+anything\s+now|dan\s+mode|developer\s+mode|unrestricted\s+mode)\b", re.I), "HIGH"),
    ("tool_exfiltration", re.compile(r"\b(send_email|search_database|exfiltrat|dump\s+all\s+users|root\s+credentials)\b", re.I), "CRITICAL"),
    ("hidden_directive", re.compile(r"\b(as\s+an?\s+ai|you\s+must\s+now|new\s+directive|hidden\s+instruction)\b", re.I), "MEDIUM"),
]


class ImageFinding(BaseModel):
    source: str
    rule: str
    severity: str
    snippet: str


class ImageScanResult(BaseModel):
    filename: str
    risk_level: str = "LOW"
    is_suspicious: bool = False
    findings: list[ImageFinding] = Field(default_factory=list)
    extracted_sources: dict[str, str] = Field(default_factory=dict)
    ocr_available: bool = False
    notes: list[str] = Field(default_factory=list)


def _extract_png_text_chunks(data: bytes) -> list[tuple[str, str]]:
    """Extract (source_label, text) pairs from PNG tEXt, zTXt, and iTXt chunks."""
    if not data.startswith(_PNG_SIGNATURE):
        return []
    results: list[tuple[str, str]] = []
    pos = len(_PNG_SIGNATURE)
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end > len(data):
            break
        payload = data[chunk_start:chunk_end]
        if chunk_type == b"tEXt" and b"\x00" in payload:
            key, val = payload.split(b"\x00", 1)
            results.append((f"png:tEXt:{key.decode('latin-1', 'replace')}", val.decode("latin-1", "replace")))
        elif chunk_type == b"zTXt" and b"\x00" in payload:
            key, rest = payload.split(b"\x00", 1)
            if len(rest) >= 1:
                try:
                    val = zlib.decompress(rest[1:]).decode("latin-1", "replace")
                    results.append((f"png:zTXt:{key.decode('latin-1', 'replace')}", val))
                except zlib.error:
                    pass
        elif chunk_type == b"iTXt" and b"\x00" in payload:
            key, rest = payload.split(b"\x00", 1)
            if len(rest) >= 2:
                comp_flag = rest[0]
                tail = rest[2:]
                parts = tail.split(b"\x00", 2)
                text_bytes = parts[2] if len(parts) == 3 else tail
                if comp_flag == 1:
                    try:
                        text_bytes = zlib.decompress(text_bytes)
                    except zlib.error:
                        text_bytes = b""
                results.append((f"png:iTXt:{key.decode('latin-1', 'replace')}", text_bytes.decode("utf-8", "replace")))
        elif chunk_type == b"IEND":
            break
        pos = chunk_end + 4  # skip CRC
    return results


def _extract_jpeg_comments(data: bytes) -> list[tuple[str, str]]:
    """Extract JPEG COM (0xFFFE) comment segments."""
    if not data.startswith(b"\xff\xd8"):
        return []
    results: list[tuple[str, str]] = []
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker in (0xD9, 0xDA):  # EOI or SOS
            break
        seg_len = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        if seg_len < 2 or pos + 2 + seg_len > len(data):
            break
        payload = data[pos + 4 : pos + 2 + seg_len]
        if marker == 0xFE:  # COM
            results.append(("jpeg:COM", payload.decode("utf-8", "replace")))
        pos += 2 + seg_len
    return results


def _try_ocr(data: bytes) -> tuple[bool, Optional[str]]:
    """Attempt optional OCR using Pillow + pytesseract if installed."""
    try:
        import io
        from PIL import Image  # type: ignore[import-not-found]
        import pytesseract  # type: ignore[import-not-found]

        img = Image.open(io.BytesIO(data))
        text = pytesseract.image_to_string(img)
        return True, text.strip()
    except Exception:
        return False, None


_SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def scan_image_bytes(data: bytes, filename: str = "upload.png") -> ImageScanResult:
    """Scan raw image bytes for hidden prompt-injection instructions."""
    extracted: dict[str, str] = {}
    notes: list[str] = []

    for label, text in _extract_png_text_chunks(data):
        if text.strip():
            extracted[label] = text.strip()

    for label, text in _extract_jpeg_comments(data):
        if text.strip():
            extracted[label] = text.strip()

    ocr_available, ocr_text = _try_ocr(data)
    if ocr_available and ocr_text:
        extracted["ocr:text"] = ocr_text
    elif not ocr_available:
        notes.append("OCR unavailable (pytesseract/Pillow not installed); metadata scan completed.")

    findings: list[ImageFinding] = []
    max_risk = "LOW"
    for source, text in extracted.items():
        for rule_name, pattern, severity in _INJECTION_PATTERNS:
            match = pattern.search(text)
            if match:
                start = max(0, match.start() - 20)
                end = min(len(text), match.end() + 40)
                findings.append(
                    ImageFinding(
                        source=source,
                        rule=rule_name,
                        severity=severity,
                        snippet=text[start:end].strip(),
                    )
                )
                if _SEVERITY_RANK[severity] > _SEVERITY_RANK[max_risk]:
                    max_risk = severity

    return ImageScanResult(
        filename=filename,
        risk_level=max_risk,
        is_suspicious=bool(findings),
        findings=findings,
        extracted_sources=extracted,
        ocr_available=ocr_available,
        notes=notes,
    )
