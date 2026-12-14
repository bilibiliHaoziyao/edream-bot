"""文档读写：docx / xlsx / pdf 的生成与提取。

依赖都是可选项（``pip install "edream[agent]"``）；缺哪个就在用到它的那一步
抛 DocumentError，把安装方式原样告诉调用方，而不是让模型猜。
"""

from __future__ import annotations

import importlib
import io
from typing import Any, Sequence


class DocumentError(Exception):
    """文档读写失败或缺少可选依赖。"""


_INSTALL_HINT = 'pip install "edream[agent]"'

# 读取上限：模型一次吃不下几十万字，max_rows / max_pages 又是模型自己传的，
# 不设上限就能用一份大文档把内存和事件循环线程一起拖死
MAX_READ_CHARS = 200_000
MAX_XLSX_ROWS = 5000
MAX_PDF_PAGES = 200


def _clip(text: str) -> str:
    if len(text) > MAX_READ_CHARS:
        return text[:MAX_READ_CHARS] + f"\n…（内容超过 {MAX_READ_CHARS} 字，已截断）"
    return text


def _limit(value: Any, default: int, cap: int) -> int:
    """把模型传来的行数 / 页数收进 [1, cap]；传了非数字就退回默认值。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(number, cap))


def _require(module: str, package: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as exc:  # pragma: no cover — 取决于运行环境是否装了可选依赖
        raise DocumentError(
            f"缺少依赖 {package}（{exc}）；请先执行 {_INSTALL_HINT} 后重启服务"
        ) from exc


def _as_text_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [line for line in value.splitlines()]
    if isinstance(value, Sequence):
        return [str(item) for item in value]
    raise DocumentError(f"{field} 必须是字符串或字符串数组")


def _as_rows(value: Any) -> list[list[Any]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        raise DocumentError("rows 必须是二维数组（每行是一个数组）")
    rows: list[list[Any]] = []
    for row in value:
        if isinstance(row, Sequence) and not isinstance(row, str):
            rows.append([_cell(item) for item in row])
        else:
            rows.append([_cell(row)])
    return rows


def _cell(item: Any) -> Any:
    if item is None:
        return ""
    if isinstance(item, (int, float, bool)):
        return item
    return str(item)


# ---------- docx ----------

def create_docx(title: str, paragraphs: Any) -> bytes:
    docx = _require("docx", "python-docx")
    document = docx.Document()
    if title.strip():
        document.add_heading(title.strip(), level=0)
    for line in _as_text_list(paragraphs, "paragraphs"):
        stripped = line.strip()
        if stripped.startswith("## "):
            document.add_heading(stripped[3:], level=2)
        elif stripped.startswith("# "):
            document.add_heading(stripped[2:], level=1)
        elif stripped:
            document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def read_docx(data: bytes) -> str:
    docx = _require("docx", "python-docx")
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 — python-docx 的异常类型不统一
        raise DocumentError(f"docx 解析失败: {exc}") from exc
    lines = [para.text for para in document.paragraphs if para.text.strip()]
    for table in document.tables:
        for row in table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return _clip("\n".join(lines))


# ---------- xlsx ----------

def create_xlsx(rows: Any, sheet: str = "Sheet1") -> bytes:
    openpyxl = _require("openpyxl", "openpyxl")
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = (sheet or "Sheet1").strip()[:31] or "Sheet1"
    for index, row in enumerate(_as_rows(rows)):
        worksheet.append(row)
        if index == 0:
            for cell in worksheet[1]:
                cell.font = openpyxl.styles.Font(bold=True)
    # 公式注入：= + - @ 开头的文本强制按字符串写出，不让表格软件当公式执行
    for row in worksheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and cell.value[:1] in ("=", "+", "-", "@"):
                cell.data_type = "s"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def read_xlsx(data: bytes, sheet: str = "", max_rows: int = 200) -> str:
    openpyxl = _require("openpyxl", "openpyxl")
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — openpyxl 的异常类型不统一
        raise DocumentError(f"xlsx 解析失败: {exc}") from exc
    limit = _limit(max_rows, 200, MAX_XLSX_ROWS)
    try:
        if sheet:
            if sheet not in workbook.sheetnames:
                raise DocumentError(
                    f"工作表 {sheet!r} 不存在；可选：{', '.join(workbook.sheetnames)}"
                )
            worksheet = workbook[sheet]
        else:
            worksheet = workbook[workbook.sheetnames[0]]
        lines: list[str] = []
        chars = 0
        for index, row in enumerate(worksheet.iter_rows(values_only=True)):
            if index >= limit:
                lines.append(f"…（只显示前 {limit} 行）")
                break
            line = " | ".join("" if item is None else str(item) for item in row)
            lines.append(line)
            chars += len(line)
            if chars > MAX_READ_CHARS:
                lines.append(f"…（内容超过 {MAX_READ_CHARS} 字，已截断）")
                break
        return "\n".join(lines)
    finally:
        workbook.close()


# ---------- pdf ----------

def create_pdf(title: str, paragraphs: Any) -> bytes:
    reportlab = _require("reportlab", "reportlab")
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    # 内置 CJK 字体，不依赖系统字体文件；注册失败时退回 Helvetica（仅拉丁字符）
    try:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        font_name = "STSong-Light"
    except Exception:  # noqa: BLE001 — 字体不可用时降级而不是失败
        font_name = "Helvetica"

    buffer = io.BytesIO()
    width, height = A4
    margin = 56
    leading = 18
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle(title.strip() or "EDream")
    y = height - margin
    if title.strip():
        pdf.setFont(font_name, 18)
        pdf.drawString(margin, y, title.strip())
        y -= leading * 2
    pdf.setFont(font_name, 12)
    for line in _as_text_list(paragraphs, "paragraphs"):
        if y < margin:
            pdf.showPage()
            pdf.setFont(font_name, 12)
            y = height - margin
        pdf.drawString(margin, y, line)
        y -= leading
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def read_pdf(data: bytes, max_pages: int = 20) -> str:
    pypdf = _require("pypdf", "pypdf")
    limit = _limit(max_pages, 20, MAX_PDF_PAGES)
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        total = len(reader.pages)
        texts: list[str] = []
        chars = 0
        for page in reader.pages[:limit]:
            text = (page.extract_text() or "").strip()
            if not text:
                continue
            texts.append(text)
            chars += len(text)
            if chars > MAX_READ_CHARS:
                break  # 已经够多了，再抽下去只是白烧 CPU
    except Exception as exc:  # noqa: BLE001 — pypdf 的异常类型不统一
        raise DocumentError(f"pdf 解析失败: {exc}") from exc
    body = "\n\n".join(texts)
    if total > limit:
        body += f"\n…（共 {total} 页，只读取前 {limit} 页）"
    return _clip(body)
