"""Doc-drift guards: the reference document against the code it describes."""

import inspect
import re
from pathlib import Path

from django.conf import settings

from bills import parser_codes
from bills.parsing import api

DOCUMENT = Path(settings.BASE_DIR) / "docs" / "parser-authoring.md"
PLUGINS = Path(settings.BASE_DIR) / "bills" / "parsing" / "plugins.py"
REGISTRY = Path(settings.BASE_DIR) / "bills" / "parsing" / "registry.py"
NON_CALLABLE = ("AMOUNT", "API_VERSION", "DATE", "NUMBER", "PERIOD", "QUANTITY")
RAISED = (
    re.compile(r'PluginRejected\("([a-z_]+)"\)'),
    re.compile(r'PluginError\([^,\n]+,\s*"([a-z_]+)"'),
    re.compile(r'\(\s*\w+,\s*[A-Z_]+,\s*MAX_[A-Z]+,\s*"([a-z_]+)"\s*\)'),
    re.compile(r'errors\.append\(\(\s*[\w.]+\s*,\s*"([a-z_]+)"\s*\)\)'),
    re.compile(r'errors\.extend\(\(\s*\w+\s*,\s*"([a-z_]+)"\s*\)'),
    re.compile(r'record_failure\([^)]*"([a-z_]+)"\)'),
)


def section(title):
    """One top-level section of the reference document, without the next heading."""
    text = DOCUMENT.read_text(encoding="utf-8")
    start = text.index(f"## {title}") + len(title) + 3
    rest = text[start:]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def rows_of(chunk):
    """The table body rows: every line whose first cell opens with a code span."""
    return [line for line in chunk.splitlines() if line.startswith("| `")]


def cells_of(row):
    return [cell.strip() for cell in row.strip("|").split("|")]


def span_of(row):
    return re.match(r"`([^`]+)`", cells_of(row)[0]).group(1)


def name_of(row):
    return span_of(row).split("(")[0].split(" ")[0]


def split_top_level(text):
    """Split on the commas outside any bracket, so a signature keeps its groups together."""
    items, depth, current = [], 0, ""
    for character in text:
        if character in "([{":
            depth += 1
        elif character in ")]}":
            depth -= 1
        if character == "," and depth == 0:
            items.append(current)
            current = ""
        else:
            current += character
    if current.strip():
        items.append(current)
    return [item.strip() for item in items]


def documented_tokens(signature):
    """Parameter tokens from a documented signature, with defaults dropped."""
    inner = signature[signature.index("(") + 1 : signature.rindex(")")]
    return [item.split("=", 1)[0].strip() for item in split_top_level(inner) if item]


def live_tokens(target):
    """Parameter tokens from the live signature: names, variadics and the keyword-only marker."""
    tokens, starred = [], False
    for parameter in inspect.signature(target).parameters.values():
        if parameter.kind is parameter.VAR_POSITIONAL:
            tokens.append(f"*{parameter.name}")
        elif parameter.kind is parameter.VAR_KEYWORD:
            tokens.append(f"**{parameter.name}")
        elif parameter.kind is parameter.KEYWORD_ONLY:
            if not starred:
                tokens.append("*")
                starred = True
            tokens.append(parameter.name)
        else:
            tokens.append(parameter.name)
    return tokens


def code_rows(chunk):
    rows = []
    for row in rows_of(chunk):
        cells = cells_of(row)
        rows.append((cells[0].strip("`"), cells[1], cells[2]))
    return rows


def test_the_api_reference_covers_every_exported_name():
    rows = rows_of(section("Public API reference"))
    assert len(rows) == len(api.__all__)
    assert {name_of(row) for row in rows} == set(api.__all__)


def test_each_documented_signature_is_the_live_one():
    documented = {name_of(row): span_of(row) for row in rows_of(section("Public API reference"))}
    for name in api.__all__:
        target = getattr(api, name)
        signature = documented[name]
        if name in NON_CALLABLE:
            assert not callable(target), name
            assert signature == name, name
            continue
        assert signature.startswith(f"{name}("), name
        assert documented_tokens(signature) == live_tokens(target), name


def test_the_document_reproduces_the_authored_code_table():
    chunk = section("Rejection codes")
    assert chunk.count("| Code | Cause | Fix |") == 2
    _, load, match = chunk.split("| Code | Cause | Fix |")

    authored_load = code_rows(load)
    assert {code for code, _, _ in authored_load} == set(parser_codes.LOAD_CODES)
    assert len(authored_load) == len(parser_codes.LOAD_CODES)
    for code, cause, fix in authored_load:
        assert (cause, fix) == parser_codes.LOAD_CODES[code], code

    authored_match = code_rows(match)
    assert {code for code, _, _ in authored_match} == set(parser_codes.MATCH_FAILURES)
    for code, cause, fix in authored_match:
        assert (cause, fix) == parser_codes.MATCH_FAILURES[code], code


def test_every_code_the_loader_raises_is_documented_and_no_other():
    found = set()
    for path in (PLUGINS, REGISTRY):
        text = path.read_text(encoding="utf-8")
        for pattern in RAISED:
            found |= set(pattern.findall(text))
    match_failures = found & set(parser_codes.MATCH_FAILURES)
    assert match_failures == set(parser_codes.MATCH_FAILURES)
    load_codes = found - set(parser_codes.MATCH_FAILURES) - {"contract_failure"}
    assert load_codes == set(parser_codes.LOAD_CODES)


def test_the_first_invoice_guide_tests_the_parser_before_the_vendor_exists():
    guide = section("The two scenarios").split("### The vendor changes the structure")[0]
    steps = [line for line in guide.splitlines() if re.match(r"^\| \d+ \|", line)]
    trial = next(index for index, step in enumerate(steps) if "parser_try" in step)
    vendor = next(index for index, step in enumerate(steps) if "Create the vendor" in step)
    assert trial < vendor
