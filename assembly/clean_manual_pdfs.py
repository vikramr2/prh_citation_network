#!/usr/bin/env python3
"""Strip unneeded pages (ads, comment threads, quizzes, blank sheets, endpapers) from
the PDFs that were found by hand and dropped into papers/.

The untouched originals are kept in cache/originals/ and every run rebuilds the
cleaned file from them, so the page lists below can be edited and re-run safely.
Needs pikepdf (pip install pikepdf) and poppler's pdftotext.

Run:  cache/venv/bin/python assembly/clean_manual_pdfs.py
"""

import shutil
import subprocess
from pathlib import Path

import pikepdf

ROOT = Path(__file__).resolve().parent.parent  # repo root (this file is in assembly/)
PAPERS = ROOT / "papers"
ORIGINALS = ROOT / "cache" / "originals"

# file -> pages to KEEP (1-based, inclusive ranges); "drop_textless" additionally drops
# pages with no extractable text inside the kept ranges (full-page ad images).
CLEANUP = {
    # Blog printout: last page is only the site footer.
    "10_Cheng_et_al_2026.pdf": {"keep": [(1, 9)]},
    # Last page is a blank page with only the proceedings header.
    "12_Cook_1977_Wu_Reflection.pdf": {"keep": [(1, 13)]},
    # Library scan: drop cover/endpapers (1-4), blank verso (8), blank back of the
    # fold-out diagram (131; the diagram itself is 132-134), and the publisher's
    # "Mr. Murray's general list of works" ads plus back endpapers (521-556).
    "14_Darwin_1859.pdf": {"keep": [(5, 7), (9, 130), (132, 520)]},
    # Page 1 is an ebook-conversion metadata card, not part of the book.
    "16_Deutsch_1988.pdf": {"keep": [(2, 125)]},
    # Blank pages 7 and 19.
    "55_Nadler_2006.pdf": {"keep": [(1, 6), (8, 18), (20, 300)]},
    # Blank verso pages (header only) 2, 4, 210, 274, 342, 456.
    "59_Plato_375BC.pdf": {"keep": [(1, 1), (3, 3), (5, 209), (211, 273),
                                    (275, 341), (343, 455), (457, 484)]},
    # Bookey summary: keep "About the book/author", contents, chapter summaries and
    # quotes from the book; drop Bookey cover/promo (1-2), the generated Q&A (209-405)
    # and quizzes (407-448), and the full-page app ads scattered throughout.
    "70_vonnegut_1981.pdf": {"keep": [(3, 151), (153, 207)], "drop_textless": True},
    # LessWrong printout: the post ends on page 8; pages 9-30 are the comment thread
    # and "recommended posts" lists (the first comment begins at the foot of page 8).
    "75_Wentworth_2021.pdf": {"keep": [(1, 8)]},
}


def has_text(pdf, page):
    out = subprocess.run(["pdftotext", "-q", "-f", str(page), "-l", str(page), str(pdf), "-"],
                         capture_output=True, text=True, check=False).stdout
    return bool(out.split())


def clean(name, spec):
    current = PAPERS / name
    original = ORIGINALS / name
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    if not original.exists():
        shutil.copy2(current, original)
    src = pikepdf.open(original)
    n = len(src.pages)
    pages = [p for a, b in spec["keep"] for p in range(a, b + 1)]
    assert pages and max(pages) <= n, f"{name}: page list exceeds {n} pages"
    if spec.get("drop_textless"):
        pages = [p for p in pages if has_text(original, p)]
    # pikepdf (qpdf) copies pages with their shared fonts/images intact, copes with the
    # malformed object streams in some of these files, and leaves the text layer as is.
    out = pikepdf.new()
    for p in pages:
        out.pages.append(src.pages[p - 1])
    out.remove_unreferenced_resources()
    tmp = current.with_suffix(".tmp")
    out.save(tmp, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True)
    tmp.replace(current)
    print(f"{name}: {n} -> {len(pages)} pages")


def main():
    for name, spec in CLEANUP.items():
        clean(name, spec)


if __name__ == "__main__":
    main()
