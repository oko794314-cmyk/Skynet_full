"""Office files: presentations, spreadsheets, documents. Saved in Documents/Skynet and opened."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .. import config
from .base import Context, SESSION, ToolError, section, tool

section(__name__, "office")


def _safe(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\n\r\t]+', " ", name).strip()[:60]
    return name or "Скайнет"


def _out(title: str, ext: str, cfg) -> Path:
    d = config.documents_dir(cfg)
    p = d / f"{_safe(title)}.{ext}"
    if p.exists():
        p = d / f"{_safe(title)} {datetime.now():%H-%M-%S}.{ext}"
    return p


def _open(p: Path, open_it: bool) -> None:
    if not open_it:
        return
    try:
        if sys.platform == "win32":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


SLIDES_SCHEMA = {
    "type": "array",
    "description": "слайди по порядку",
    "items": {"type": "object", "properties": {
        "title": {"type": "string"},
        "bullets": {"type": "array", "items": {"type": "string"}, "description": "3–5 коротких пунктів"},
    }, "required": ["title"]},
}


def build_presentation(title: str, slides: list[dict], path: Path, subtitle: str = "") -> Path:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Emu, Pt

    bg, accent, fg, dim = RGBColor(0x10, 0x14, 0x1C), RGBColor(0x3D, 0xA5, 0xFF), RGBColor(0xF2, 0xF4, 0xF8), RGBColor(0xA8, 0xB0, 0xBF)
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
    W, H = prs.slide_width, prs.slide_height
    blank = prs.slide_layouts[6]

    def base():
        s = prs.slides.add_slide(blank)
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = bg
        bar = s.shapes.add_shape(1, 0, 0, Emu(140000), H)
        bar.fill.solid()
        bar.fill.fore_color.rgb = accent
        bar.line.fill.background()
        return s

    def text(s, x, y, w, h, value, size, color, bold=False):
        tb = s.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.text = value
        for par in tf.paragraphs:
            for r in par.runs:
                r.font.size, r.font.bold, r.font.color.rgb = Pt(size), bold, color
        return tf

    s = base()
    text(s, Emu(900000), Emu(2300000), W - Emu(1800000), Emu(1400000), title, 44, fg, True)
    if subtitle:
        text(s, Emu(900000), Emu(3700000), W - Emu(1800000), Emu(800000), subtitle, 22, dim)

    for sl in slides:
        s = base()
        text(s, Emu(900000), Emu(500000), W - Emu(1800000), Emu(1000000), str(sl.get("title", "")), 34, fg, True)
        bullets = [str(b) for b in (sl.get("bullets") or [])][:7]
        if bullets:
            tb = s.shapes.add_textbox(Emu(900000), Emu(1700000), W - Emu(1800000), H - Emu(2300000))
            tf = tb.text_frame
            tf.word_wrap = True
            for i, b in enumerate(bullets):
                par = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                par.text = "•  " + b
                par.space_after = Pt(14)
                for r in par.runs:
                    r.font.size, r.font.color.rgb = Pt(22), fg
    prs.save(str(path))
    return path


@tool("make_presentation", "Створити презентацію PowerPoint (.pptx) і відкрити її. Сам придумай зміст слайдів.",
      {"title": {"type": "string"}, "subtitle": {"type": "string"}, "slides": SLIDES_SCHEMA},
      ["title", "slides"], level=SESSION, heavy=True, timeout=40)
def make_presentation(title: str, slides: list, ctx: Context, subtitle: str = "") -> str:
    if not isinstance(slides, list) or not slides:
        raise ToolError("потрібен список слайдів")
    p = build_presentation(title, slides, _out(title, "pptx", ctx.cfg), subtitle)
    _open(p, ctx.extra.get("open_files", True))
    return f"презентація збережена ({len(slides) + 1} слайдів): {p}. Відкриття запущено; чи відкрилась, не перевірено."


def _num(v):
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip().replace(" ", "").replace(" ", "")
    if re.fullmatch(r"-?\d+([.,]\d+)?", s):
        return float(s.replace(",", ".")) if re.search(r"[.,]", s) else int(s)
    return v


def fix_rows(headers: list, rows: list) -> list:
    """Models sometimes send all cells as one flat list: cut it into rows of the header's width."""
    n = max(1, len(headers))
    if rows and all(not isinstance(r, list) for r in rows):
        flat = list(rows)
        if n > 1 and len(flat) % n == 0:
            return [flat[i:i + n] for i in range(0, len(flat), n)]
        return [[v] for v in flat]
    return [r if isinstance(r, list) else [r] for r in rows]


def build_spreadsheet(title: str, headers: list, rows: list, path: Path, totals: bool = False) -> Path:
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _safe(title)[:30]
    ws.append([str(h) for h in headers])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2F6FDB")
    for r in rows:
        ws.append([_num(v) for v in (r if isinstance(r, list) else [r])])
    last = ws.max_row
    if totals and last > 1:
        tot = ["Разом"]
        for col in range(2, len(headers) + 1):
            letter = get_column_letter(col)
            numeric = any(isinstance(ws.cell(row=i, column=col).value, (int, float)) for i in range(2, last + 1))
            tot.append(f"=SUM({letter}2:{letter}{last})" if numeric else "")
        ws.append(tot)
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for col in range(1, len(headers) + 1):
        width = max(len(str(ws.cell(row=i, column=col).value or "")) for i in range(1, ws.max_row + 1))
        ws.column_dimensions[get_column_letter(col)].width = min(50, max(10, width + 2))
    ws.freeze_panes = "A2"
    wb.save(str(path))
    return path


@tool("make_spreadsheet", "Створити таблицю Excel (.xlsx) і відкрити. totals=true додає рядок «Разом» з формулами.",
      {"title": {"type": "string"},
       "headers": {"type": "array", "items": {"type": "string"}},
       "rows": {"type": "array", "description": "рядки: кожен рядок окремий масив, напр. [[\"Їжа\", \"3000\"], [\"Проїзд\", \"800\"]]",
                "items": {"type": "array", "items": {"type": "string"}}},
       "totals": {"type": "boolean"}},
      ["title", "headers", "rows"], level=SESSION, heavy=True, timeout=30)
def make_spreadsheet(title: str, headers: list, rows: list, ctx: Context, totals: bool = False) -> str:
    rows = fix_rows(headers, rows)
    p = build_spreadsheet(title, headers, rows, _out(title, "xlsx", ctx.cfg), totals)
    _open(p, ctx.extra.get("open_files", True))
    return f"таблиця збережена ({len(rows)} рядків): {p}. Відкриття запущено; чи відкрилась, не перевірено."


def build_document(title: str, body: str, path: Path) -> Path:
    import docx

    d = docx.Document()
    d.add_heading(title, 0)
    for line in body.splitlines():
        s = line.rstrip()
        if not s:
            continue
        if s.startswith("### "):
            d.add_heading(s[4:], 3)
        elif s.startswith("## "):
            d.add_heading(s[3:], 2)
        elif s.startswith("# "):
            d.add_heading(s[2:], 1)
        elif re.match(r"^\s*[-*•] ", s):
            d.add_paragraph(re.sub(r"^\s*[-*•] ", "", s), style="List Bullet")
        elif re.match(r"^\s*\d+[.)] ", s):
            d.add_paragraph(re.sub(r"^\s*\d+[.)] ", "", s), style="List Number")
        else:
            d.add_paragraph(s)
    d.save(str(path))
    return path


@tool("make_document", "Створити документ Word (.docx) і відкрити. Текст пиши з заголовками '#', '##' і пунктами '-'.",
      {"title": {"type": "string"}, "text": {"type": "string"}}, ["title", "text"], level=SESSION, heavy=True, timeout=30)
def make_document(title: str, text: str, ctx: Context) -> str:
    p = build_document(title, text, _out(title, "docx", ctx.cfg))
    _open(p, ctx.extra.get("open_files", True))
    return f"документ збережено: {p}. Відкриття запущено; чи відкрилась, не перевірено."


def backup(p: Path) -> Path:
    """A copy in Skynet's folder before changing the person's own file."""
    import shutil

    d = config.home() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    b = d / f"{datetime.now():%Y%m%d-%H%M%S}-{p.name}"
    shutil.copy2(p, b)
    olds = sorted(d.iterdir())  # keep the last 50
    for old in olds[:-50]:
        try:
            old.unlink()
        except OSError:
            pass
    return b


@tool("edit_spreadsheet", "Змінити наявну таблицю Excel: add_rows дописує рядки в кінець, cells ставить значення клітинок "
      "({\"B3\": \"500\"}). Перед зміною робить резервну копію.",
      {"path": {"type": "string"}, "sheet": {"type": "string", "description": "аркуш (необов'язково)"},
       "add_rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
       "cells": {"type": "object", "description": "адреса → значення, напр. {\"B3\": \"500\", \"C10\": \"=SUM(C2:C9)\"}"}},
      ["path"], level=SESSION, timeout=30)
def edit_spreadsheet(path: str, sheet: str = "", add_rows: list | None = None, cells: dict | None = None) -> str:
    import openpyxl
    from openpyxl.utils.cell import coordinate_from_string

    from .files import _expand

    p = _expand(path)
    if not p.is_file():
        raise ToolError(f"немає такого файлу: {p}")
    if p.suffix.lower() not in (".xlsx", ".xlsm"):
        raise ToolError("вмію змінювати лише .xlsx")
    if not add_rows and not cells:
        raise ToolError("нічого змінювати: дай add_rows або cells")
    for addr in (cells or {}):
        try:
            coordinate_from_string(str(addr).upper())
        except Exception:  # noqa: BLE001  openpyxl raises its own error type
            raise ToolError(f"неправильна адреса клітинки: {addr}") from None
    wb = openpyxl.load_workbook(str(p), keep_vba=p.suffix.lower() == ".xlsm")
    if sheet:
        match = [ws for ws in wb.worksheets if ws.title.lower() == sheet.lower()]
        if not match:
            raise ToolError(f"немає аркуша «{sheet}». Є: {', '.join(wb.sheetnames)}")
        ws = match[0]
    else:
        ws = wb.active
    b = backup(p)
    n = 0
    for r in fix_rows([None] * max(1, ws.max_column), add_rows or []):
        ws.append([_num(v) for v in r])
        n += 1
    for addr, v in (cells or {}).items():
        ws[str(addr).upper()] = _num(v) if not str(v).startswith("=") else str(v)
    try:
        wb.save(str(p))
    except PermissionError:
        raise ToolError("файл відкритий в Excel: закрий його і спробуй ще раз") from None
    return f"змінено {p.name}: +{n} рядків, {len(cells or {})} клітинок (копія до змін: {b.name})"
