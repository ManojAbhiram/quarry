"""Render the Quarry documentation set with its print stylesheet and vector diagrams."""
import argparse
import re
import subprocess
from datetime import date
from html import escape
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from bs4 import BeautifulSoup
from playwright.sync_api import Browser, Page, sync_playwright
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, TextStringObject

HERE = Path(__file__).resolve().parent
DOCUMENTS = {
    "01-PRD": "01-Quarry-PRD",
    "02-System-Design": "02-Quarry-System-Design",
    "03-Data-Model-and-API": "03-Quarry-Data-Model-and-API",
    "04-Security-and-Compliance": "04-Quarry-Security-and-Compliance",
    "05-Deployment-and-Operations": "05-Quarry-Deployment-and-Operations",
    "06-Test-Strategy-and-QA": "06-Quarry-Test-Strategy-and-QA",
    "07-UX-and-Design-Spec": "07-Quarry-UX-and-Design-Spec",
    "08-Roadmap-and-Release-Plan": "08-Quarry-Roadmap-and-Release-Plan",
    "09-Product-Guide": "09-Quarry-Product-Guide",
}

CAPTION = re.compile(r"^```mermaid[^\n]*", re.MULTILINE)
PRINT_OPTIONS = {"print_background": True, "prefer_css_page_size": True, "tagged": True, "outline": True}


def document_metadata(markdown: str) -> tuple[str, str, str, str]:
    title = markdown.splitlines()[0].removeprefix("# Quarry ").strip()
    fields = dict(re.findall(r"^\| \*\*(.+?)\*\* \| (.*?) \|$", markdown, re.MULTILINE))
    if "Last reviewed" in fields:
        reviewed = date.fromisoformat(fields["Last reviewed"])
        return title, fields["Document"], fields["Document revision"], f"{reviewed.day} {reviewed:%B %Y}"
    _, meta, lead = re.split(r"\n\s*\n", markdown, maxsplit=3)[:3]
    edition = re.search(r"Document revision ([\d.]+)", meta)[1]
    reviewed = meta.split("Last reviewed: ", 1)[1].strip()
    return title, lead.strip(), edition, reviewed


def render_document_html(renderer: Path, source: Path, diagrams: Page, temp: Path) -> str:
    intermediate = temp / f"{source.stem}.html"
    markdown = source.read_text(encoding="utf-8")
    # Keep diagram source intact for the local vector renderer below. Newer
    # Markdown renderers otherwise try to open a second browser themselves.
    prepared = temp / source.name
    prepared.write_text(CAPTION.sub("```quarry-diagram", markdown), encoding="utf-8")
    subprocess.run(
        [str(renderer), "generate", str(prepared), str(intermediate),
         "--to", "html", "--no-chapter-breaks", "--no-confidential", "--strict", "--quiet"],
        check=True,
    )
    soup = BeautifulSoup(intermediate.read_text(encoding="utf-8"), "html.parser")
    title = soup.body.find("h1")
    title.decompose()
    index_link = soup.body.find("a", string="Documentation index")
    if index_link is not None:
        index_link.find_parent("p").decompose()
    for table in soup.body.find_all("table"):
        header = table.find("thead")
        if header is None:
            continue
        columns = [cell.get_text(strip=True) for cell in header.find_all("th")]
        if not any(columns):
            header.decompose()
            table["class"] = ["metadata"]
        elif columns == ["Table", "Key columns", "Notes"]:
            table["class"] = ["data-table"]

    headings = soup.body.find_all(re.compile(r"^h[1-6]$"))
    chapter_level = min(heading.name for heading in headings)
    contents = []
    for i, heading in enumerate(headings):
        if heading.name == chapter_level:
            heading["class"] = ["chapter-heading"]
            heading["id"] = heading.get("id") or f"chapter-{i}"
            contents.append((heading["id"], heading.get_text(" ", strip=True)))

    for i, (block, fence) in enumerate(zip(soup.select("pre > code.language-quarry-diagram"), CAPTION.findall(markdown), strict=True)):
        svg = diagrams.evaluate(
            "([id, source]) => window.__renderMermaid(id, source)",
            [f"quarry-{source.stem}-diagram-{i}", block.get_text()],
        )
        figure = soup.new_tag("figure", attrs={"class": "diagram"})
        caption = re.search(r'title="([^"]+)"', fence)
        if caption:
            label = soup.new_tag("figcaption")
            label.string = caption[1]
            figure.append(label)
        rendered = BeautifulSoup(svg, "html.parser").find("svg")
        if not rendered:
            raise ValueError(f"Could not render diagram {i + 1} in {source.name}")
        figure.append(rendered)
        block.parent.replace_with(figure)

    cover_title, lead, revision, reviewed = document_metadata(markdown)
    logo = (HERE.parents[1] / "apps/web/public/favicon.svg").read_text(encoding="utf-8")
    logo = re.sub(r"<style>.*?</style>", "", logo, flags=re.S).replace("<svg ", '<svg aria-hidden="true" ', 1)
    css = (HERE / "product-print.css").read_text(encoding="utf-8")
    toc = "".join(
        f'<li><a href="#{escape(anchor)}"><span>{escape(label)}</span><span class="toc-number" '
        f'data-anchor="{escape(anchor)}"></span></a></li>'
        for anchor, label in contents
    )
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Quarry {escape(cover_title)}</title>
<style>
{css}
:root {{ --document-title: "{cover_title.replace('"', '')}"; }}
</style></head><body>
<section class="product-cover">
  <div class="cover-brand">{logo}<span>Quarry</span></div>
  <div class="cover-copy"><h1>{escape(cover_title)}</h1><p>{escape(lead)}</p></div>
  <div class="cover-mark" aria-hidden="true">{logo}</div>
  <div class="cover-edition"><span>Revision {escape(revision)}</span><span>{escape(reviewed)}</span></div>
</section>
<nav class="contents" aria-label="Contents"><h2>Contents</h2><ol>{toc}</ol></nav>
<main>{soup.body.decode_contents()}</main>
</body></html>"""
    return html


def print_document(browser: Browser, html: str, destination: Path) -> None:
    page = browser.new_page()
    try:
        page.set_content(html, wait_until="load")
        pages = destination_pages(PdfReader(BytesIO(page.pdf(**PRINT_OPTIONS))))
        page.locator(".toc-number").evaluate_all(
            """(nodes, pages) => nodes.forEach(node => {
                const number = pages[node.dataset.anchor];
                if (!number) throw new Error('Missing PDF destination for ' + node.dataset.anchor);
                node.textContent = number;
            })""",
            pages,
        )
        rendered = page.pdf(**PRINT_OPTIONS)
        reader = PdfReader(BytesIO(rendered))
        if destination_pages(reader) != pages:
            raise ValueError(f"Adding page numbers changed the contents pagination in {destination.name}")
        headings = set(page.locator("main :is(h1, h2, h3, h4, h5, h6)").all_inner_texts())
        if normalize_bookmarks(reader.trailer["/Root"].get("/Outlines"), headings):
            PdfWriter(clone_from=reader).write(destination)
        else:
            destination.write_bytes(rendered)
    finally:
        page.close()


def destination_pages(reader: PdfReader) -> dict[str, int]:
    return {
        anchor.lstrip("/"): reader.get_destination_page_number(target) + 1
        for anchor, target in reader.named_destinations.items()
    }


def normalize_bookmarks(outline, headings: set[str]) -> bool:
    """Chromium can repeat the title of a heading moved to the next page."""
    changed = False
    item = outline.get_object().get("/First") if outline is not None else None
    while item is not None:
        node = item.get_object()
        title = node.get("/Title", "")
        half = title[: len(title) // 2]
        if half in headings and title == half * 2:
            node[NameObject("/Title")] = TextStringObject(half)
            changed = True
        changed |= normalize_bookmarks(node, headings)
        item = node.get("/Next")
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gstack-root", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=HERE / "pdf")
    parser.add_argument("documents", nargs="*", metavar="DOCUMENT")
    args = parser.parse_args()
    selected = args.documents or DOCUMENTS
    if invalid := set(selected).difference(DOCUMENTS):
        parser.error(f"Unknown document names: {', '.join(sorted(invalid))}")
    root = args.gstack_root.resolve()
    render_dir = root / "make-pdf/dist"
    renderer = render_dir / ("pdf.exe" if (render_dir / "pdf.exe").exists() else "pdf")
    diagram_bundle = root / "lib/diagram-render/dist/diagram-render.html"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp_dir, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        diagrams = browser.new_page()
        diagrams.goto(diagram_bundle.as_uri())
        diagrams.wait_for_function("typeof window.__renderMermaid === 'function'")
        for name in selected:
            destination = args.out_dir / f"{DOCUMENTS[name]}.pdf"
            html = render_document_html(renderer, HERE / f"{name}.md", diagrams, Path(temp_dir))
            print_document(browser, html, destination)
            print(destination, flush=True)
        browser.close()


if __name__ == "__main__":
    main()
