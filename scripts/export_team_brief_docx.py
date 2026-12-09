"""Export a Markdown brief to DOCX for sharing with teammates.

Supports the small Markdown subset used by docs/p31_team_brief.md: ATX headings,
paragraphs, bullet lists, numbered lists, pipe tables, fenced code blocks, bold
and inline code spans. Chinese text gets an explicit eastAsia font so Word does
not fall back to an unrelated glyph set.

Usage:
    python -B scripts/export_team_brief_docx.py \
        --input docs/p31_team_brief.md --output "docs/p31_团队说明.docx"
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

EA_FONT = "Microsoft YaHei"
MONO_FONT = "Consolas"
BODY_SIZE = Pt(10.5)


def _set_run_font(run, name: str = EA_FONT, size: Pt | None = None, bold: bool | None = None) -> None:
    run.font.name = name
    run.element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if size is not None:
        run.font.size = size
    if bold is not None:
        run.font.bold = bold


def _add_inline(paragraph, text: str, base_bold: bool = False) -> None:
    """Render **bold** and `code` spans inside one paragraph."""
    token = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")
    for piece in token.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            run = paragraph.add_run(piece[2:-2])
            _set_run_font(run, bold=True)
        elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            run = paragraph.add_run(piece[1:-1])
            _set_run_font(run, MONO_FONT, Pt(9.5))
        else:
            run = paragraph.add_run(piece)
            _set_run_font(run, bold=base_bold)


def _add_table(document: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    width = max(len(r) for r in rows)
    table = document.add_table(rows=len(rows), cols=width)
    table.style = "Light Grid Accent 1"
    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        cant_split = tr_pr.makeelement(qn("w:cantSplit"), {})
        tr_pr.append(cant_split)
    for r, row in enumerate(rows):
        for c in range(width):
            cell = table.cell(r, c)
            cell.text = ""
            paragraph = cell.paragraphs[0]
            value = row[c] if c < len(row) else ""
            _add_inline(paragraph, value, base_bold=(r == 0))
            for run in paragraph.runs:
                run.font.size = Pt(9.5)
    document.add_paragraph()


def convert(markdown: str) -> Document:
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = EA_FONT
    normal.font.size = BODY_SIZE
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), EA_FONT)

    lines = markdown.splitlines()
    i = 0
    table_rows: list[list[str]] = []
    in_code = False
    code_lines: list[str] = []

    def flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            _add_table(document, table_rows)
            table_rows = []

    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("```"):
            flush_table()
            if in_code:
                paragraph = document.add_paragraph()
                run = paragraph.add_run("\n".join(code_lines))
                _set_run_font(run, MONO_FONT, Pt(9))
                paragraph.paragraph_format.left_indent = Pt(12)
                code_lines = []
                in_code = False
            else:
                in_code = True
            i += 1
            continue
        if in_code:
            code_lines.append(line)
            i += 1
            continue

        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                i += 1
                continue
            table_rows.append(cells)
            i += 1
            continue
        flush_table()

        if not line.strip():
            i += 1
            continue
        if line.startswith("---"):
            i += 1
            continue

        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            level = len(heading.group(1))
            text = heading.group(2)
            if level == 1:
                paragraph = document.add_heading(level=0)
                run = paragraph.add_run(text)
                _set_run_font(run, bold=True, size=Pt(20))
            else:
                paragraph = document.add_heading(level=min(level - 1, 4))
                run = paragraph.add_run(text)
                _set_run_font(run, bold=True)
            i += 1
            continue

        bullet = re.match(r"^[-*]\s+(.*)$", line)
        if bullet:
            paragraph = document.add_paragraph(style="List Bullet")
            _add_inline(paragraph, bullet.group(1))
            i += 1
            continue

        numbered = re.match(r"^(\d+)[.)]\s+(.*)$", line)
        if numbered:
            paragraph = document.add_paragraph()
            paragraph.paragraph_format.left_indent = Pt(18)
            paragraph.paragraph_format.first_line_indent = Pt(-18)
            run = paragraph.add_run(numbered.group(1) + ". ")
            _set_run_font(run, bold=True)
            _add_inline(paragraph, numbered.group(2))
            i += 1
            continue

        quote = re.match(r"^>\s?(.*)$", line)
        if quote:
            paragraph = document.add_paragraph()
            paragraph.paragraph_format.left_indent = Pt(18)
            _add_inline(paragraph, quote.group(1))
            for run in paragraph.runs:
                run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            i += 1
            continue

        paragraph = document.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        _add_inline(paragraph, line)
        i += 1

    flush_table()
    return document


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    source = Path(args.input).read_text(encoding="utf-8")
    document = convert(source)
    out = Path(args.output)
    document.save(out)

    # reopen and report structure so the check is not just "file exists"
    check = Document(out)
    tables = len(check.tables)
    headings = sum(1 for p in check.paragraphs if p.style.name.startswith(("Heading", "Title")))
    print(f"saved {out} ({out.stat().st_size} bytes), paragraphs={len(check.paragraphs)}, "
          f"headings={headings}, tables={tables}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
