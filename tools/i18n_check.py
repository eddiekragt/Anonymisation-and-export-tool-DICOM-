"""Check the Dutch -> English translation catalog.

Usage:
    python tools/i18n_check.py            # report missing / unused keys, exit 1 when keys are missing
    python tools/i18n_check.py --merge    # first merge dicom_export/i18n/parts/*.json into en.json

Keys are collected from:
  * Python:     _("...")             (first argument must be a string literal)
  * Templates:  {{ _('...') }}
  * JavaScript: T('...') / T("...")
"""
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "dicom_export"
CATALOG = PACKAGE / "i18n" / "en.json"
PARTS = PACKAGE / "i18n" / "parts"

TEMPLATE_CALL = re.compile(r"""\b_\(\s*(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)")""")
JS_CALL = re.compile(r"""\bT\(\s*(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)")""")
JS_DYNAMIC = re.compile(r"""\bT\(\s*[`a-zA-Z]""")


def unescape(text):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text)


def python_keys(path):
    keys, problems = {}, []
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                keys.setdefault(node.args[0].value, set()).add(f"{path.relative_to(ROOT)}:{node.lineno}")
            else:
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: _() without a literal string")
    return keys, problems


def pattern_keys(path, pattern, dynamic=None):
    text = path.read_text(encoding="utf-8")
    keys = {}
    for match in pattern.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        keys.setdefault(unescape(match.group(1) if match.group(1) is not None else match.group(2)), set()).add(f"{path.relative_to(ROOT)}:{line}")
    problems = []
    if dynamic:
        for match in dynamic.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            problems.append(f"{path.relative_to(ROOT)}:{line}: T() without a literal string")
    return keys, problems


def collect():
    keys, problems = {}, []
    def add(found, issues):
        for key, places in found.items(): keys.setdefault(key, set()).update(places)
        problems.extend(issues)
    for path in sorted(PACKAGE.rglob("*.py")): add(*python_keys(path))
    for path in sorted((PACKAGE / "templates").glob("*.html")): add(*pattern_keys(path, TEMPLATE_CALL))
    for path in sorted((PACKAGE / "static").glob("*.js")): add(*pattern_keys(path, JS_CALL, JS_DYNAMIC))
    return keys, problems


def merge_parts():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.is_file() else {}
    for part in sorted(PARTS.glob("*.json")):
        for key, value in json.loads(part.read_text(encoding="utf-8")).items():
            if key in catalog and catalog[key] != value:
                print(f"conflict ({part.name}): {key!r}: {catalog[key]!r} vs {value!r}")
            catalog.setdefault(key, value)
    CATALOG.write_text(json.dumps(dict(sorted(catalog.items())), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def load_catalog():
    """en.json plus any not-yet-merged parts (read only)."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.is_file() else {}
    for part in sorted(PARTS.glob("*.json")):
        for key, value in json.loads(part.read_text(encoding="utf-8")).items(): catalog.setdefault(key, value)
    return catalog


def check():
    catalog = load_catalog()
    keys, problems = collect()
    missing = sorted(f"{min(keys[key])}: {key}" for key in set(keys) - set(catalog))
    unused = sorted(set(catalog) - set(keys))
    empty = sorted(key for key, value in catalog.items() if not str(value).strip())
    placeholders = sorted(key for key, value in catalog.items()
                          if set(re.findall(r"\{(\w+)\}", key)) != set(re.findall(r"\{(\w+)\}", str(value))))
    return missing, unused, empty, placeholders, problems


def main():
    if "--merge" in sys.argv:
        merge_parts()
    missing, unused, empty, placeholders, problems = check()
    for title, items in (("Missing English translation", missing), ("Empty translation", empty),
                         ("Placeholder mismatch", placeholders), ("Problems", problems), ("Unused keys", unused)):
        if items:
            print(f"{title} ({len(items)}):")
            for item in items:
                print(f"  {item}")
    return 1 if (missing or empty or placeholders or problems) else 0


if __name__ == "__main__":
    sys.exit(main())
