"""Convert the project's simple Markdown documents to structured XML.

Existing outputs are never overwritten. Run with source paths as arguments.
"""
import argparse
from pathlib import Path
import re
import xml.etree.ElementTree as ET

INLINE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)|\x60([^\x60]+)\x60|\*\*([^*]+)\*\*")
HEADING = re.compile(r"^(#{1,6}) (.+)$")
ITEM = re.compile(r"^(\d+\.|[-*]) (.+)$")
SEPARATOR = re.compile(r"^\|[\s:|\-]+\|$")
RENAMES = {"GOAL.md": "GOAL.xml", "FL_VALIDATION.md": "FL_VALIDATION.xml",
           "WORKLOG.md": "WORKLOG.xml"}
KINDS = {"GOAL.md": "goal", "FL_VALIDATION.md": "validation", "WORKLOG.md": "worklog"}
MIXED = {"title", "p", "item", "cell", "code", "link", "strong", "pre"}


def inline(parent, text):
    last = None
    pos = 0
    for match in INLINE.finditer(text):
        prefix = text[pos:match.start()]
        if last is None:
            parent.text = (parent.text or "") + prefix
        else:
            last.tail = (last.tail or "") + prefix
        label, href, code, strong = match.groups()
        if href is not None:
            last = ET.SubElement(parent, "link", {"href": href})
            last.text = label
        else:
            last = ET.SubElement(parent, "code" if code is not None else "strong")
            last.text = code if code is not None else strong
        pos = match.end()
    if last is None:
        parent.text = (parent.text or "") + text[pos:]
    else:
        last.tail = (last.tail or "") + text[pos:]


def plain(text):
    return INLINE.sub(lambda m: m.group(1) or m.group(3) or m.group(4) or "", text)


def pretty(element, depth=0):
    if element.tag in MIXED or not len(element):
        return
    element.text = "\n" + "  " * (depth + 1)
    for index, child in enumerate(element):
        pretty(child, depth + 1)
        child.tail = "\n" + "  " * (depth if index == len(element) - 1 else depth + 1)


def convert(source):
    text = source.read_text(encoding="utf-8-sig")
    for old, new in RENAMES.items():
        text = text.replace(old, new)
    lines = text.splitlines()
    root = ET.Element(KINDS[source.name], {"version": "1", "lang": "ru"})
    stack = [(0, root)]
    expected = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        heading = HEADING.match(line)
        if heading:
            level, title = len(heading.group(1)), heading.group(2)
            if level == 1:
                parent = root
            else:
                while stack[-1][0] >= level:
                    stack.pop()
                parent = ET.SubElement(stack[-1][1], "section")
                stack.append((level, parent))
            inline(ET.SubElement(parent, "title"), title)
            expected.append(plain(title))
            i += 1
            continue
        parent = stack[-1][1]
        if line.startswith("\x60\x60\x60"):
            language = line[3:].strip()
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("\x60\x60\x60"):
                body.append(lines[i])
                i += 1
            if i == len(lines):
                raise ValueError("Unclosed code fence")
            value = "\n".join(body)
            ET.SubElement(parent, "pre", {"language": language}).text = value
            expected.append(value)
            i += 1
            continue
        if line.startswith("|"):
            table = ET.SubElement(parent, "table")
            first = True
            while i < len(lines) and lines[i].strip().startswith("|"):
                row = lines[i].strip()
                if not SEPARATOR.match(row):
                    node = ET.SubElement(table, "header" if first else "row")
                    for cell in row.strip("|").split("|"):
                        cell = cell.strip()
                        inline(ET.SubElement(node, "cell"), cell)
                        expected.append(plain(cell))
                    first = False
                i += 1
            continue
        item = ITEM.match(line)
        if item:
            ordered = item.group(1)[0].isdigit()
            node = ET.SubElement(parent, "list", {"ordered": str(ordered).lower()})
            while i < len(lines):
                match = ITEM.match(lines[i].strip())
                if not match or match.group(1)[0].isdigit() != ordered:
                    break
                inline(ET.SubElement(node, "item"), match.group(2))
                expected.append(plain(match.group(2)))
                i += 1
            continue
        paragraph = [line]
        i += 1
        while i < len(lines):
            following = lines[i].strip()
            if (not following or HEADING.match(following) or ITEM.match(following)
                    or following.startswith(("|", "\x60\x60\x60"))):
                break
            paragraph.append(following)
            i += 1
        value = " ".join(paragraph)
        inline(ET.SubElement(parent, "p"), value)
        expected.append(plain(value))
    pretty(root)
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    parsed = ET.fromstring(data)
    normalize = lambda s: " ".join(s.split())
    actual = [normalize("".join(e.itertext())) for e in parsed.iter()
              if e.tag in {"title", "p", "item", "cell", "pre"}]
    if actual != [normalize(s) for s in expected]:
        raise ValueError("Text verification failed")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    for source in args.sources:
        output = source.with_suffix(".xml")
        if output.exists():
            raise FileExistsError(output)
        data = convert(source)
        with output.open("xb") as target:
            target.write(data)
        print(output)


if __name__ == "__main__":
    main()
