"""Validate the project's XML records and their local links without network access."""
from pathlib import Path
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

RECORDS = {
    "GOAL.xml": "goal",
    "FL_VALIDATION.xml": "validation",
    "WORKLOG.xml": "worklog",
    "WRAPPER_ARCHITECTURE.xml": "architecture",
    "release-readiness.xml": "release-readiness",
}


def validate(root: Path) -> list[str]:
    errors = []
    for filename, tag in RECORDS.items():
        path = root / filename
        try:
            document = ET.parse(path).getroot()
        except (OSError, ET.ParseError) as error:
            errors.append(f"{filename}: {error}")
            continue
        if document.tag != tag or document.get("version") != "1":
            errors.append(f"{filename}: expected {tag} version 1")
        if not (document.findtext("title") or "").strip():
            errors.append(f"{filename}: missing title")
        for node in document.iter("section"):
            if not (node.findtext("title") or "").strip():
                errors.append(f"{filename}: section without title")
        for node in document.iter("list"):
            if node.get("ordered") not in {"true", "false"} or any(
                child.tag != "item" for child in node
            ):
                errors.append(f"{filename}: invalid list")
        for table in document.iter("table"):
            rows = list(table)
            width = len(rows[0]) if rows else 0
            if (not width or rows[0].tag != "header" or any(
                row.tag != "row" for row in rows[1:]
            ) or any(len(row) != width or any(c.tag != "cell" for c in row) for row in rows)):
                errors.append(f"{filename}: invalid table")
        for link in document.iter("link"):
            href = link.get("href", "")
            target = urlsplit(href)
            if not href:
                errors.append(f"{filename}: empty link")
            elif not target.scheme and target.path:
                if not (path.parent / unquote(target.path)).exists():
                    errors.append(f"{filename}: missing link target {href}")
    return errors


if __name__ == "__main__":
    problems = validate(Path(__file__).resolve().parents[1])
    if problems:
        print("\n".join(problems))
        raise SystemExit(1)
    print("XML records and local links OK")
