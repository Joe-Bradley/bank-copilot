import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pypdf import PdfReader

KnowledgeKind = Literal["product", "reference"]
CHUNK_SIZE = 900
CHUNK_OVERLAP = 100
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*$")


class ProductSource(BaseModel):
    file: str
    section: str
    page: int | None = Field(default=None, exclude_if=lambda page: page is None, ge=1)


@dataclass(frozen=True)
class Chunk:
    text: str
    source: ProductSource
    kind: KnowledgeKind
    aliases: tuple[str, ...] = ()

    @property
    def search_text(self) -> str:
        return " ".join((self.source.section, *self.aliases, self.text))


def split_text(text: str):
    text = text.strip()
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            boundary = max(text.rfind(separator, start + CHUNK_SIZE // 2, end)
                           for separator in ("\n", "。", "！", "？", ". "))
            if boundary >= 0:
                end = boundary + 1
        chunk = text[start:end].strip()
        if chunk:
            yield chunk
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP


def markdown_sections(text: str, title: str, kind: KnowledgeKind):
    lines: list[str] = []
    fence = None
    include_section = True
    for line in text.splitlines():
        marker = line.lstrip()[:3]
        if marker in {"```", "~~~"}:
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
        heading = None if fence else HEADING.fullmatch(line)
        if heading:
            if include_section:
                yield title, "\n".join(lines)
            title = heading[2].strip()
            lines = []
            include_section = kind != "product" or len(heading[1]) > 1
        else:
            lines.append(line)
    if include_section:
        yield title, "\n".join(lines)


def document_chunks(path: Path, file: str):
    kind: KnowledgeKind = "product" if path.stem == "products" or path.parent.name == "products" else "reference"
    if path.suffix.lower() == ".pdf":
        with path.open("rb") as stream:
            reader = PdfReader(stream)
            for page_number, page in enumerate(reader.pages, start=1):
                source = ProductSource(file=file, section=path.stem, page=page_number)
                for text in split_text(page.extract_text() or ""):
                    yield Chunk(text, source, kind)
        return

    for heading, body in markdown_sections(path.read_text(encoding="utf-8"), path.stem, kind):
        names = tuple(name.strip() for name in heading.split("|") if name.strip())
        if not names:
            continue
        source = ProductSource(file=file, section=names[0])
        aliases = names if kind == "product" else ()
        for text in split_text(body):
            yield Chunk(text, source, kind, aliases)
