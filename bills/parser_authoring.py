"""Authoring diagnostics for the installed parsers: command line only, never a view.

Everything here can print invoice text and parser source, so no view, URL or template
imports this module; ``bills.parser_codes`` holds the text a page is allowed to render.
Nothing in this module writes: no attempt row, no document state, no registry cache.
"""

import json
import os
import stat
import sys
import traceback
import types
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from django.core.exceptions import ValidationError

from .models import Document, Vendor
from .parser_codes import cause, fix
from .parser_profiles import SHORT_FINGERPRINT, recorded_routing
from .parsing import plugins, registry
from .parsing.plugins import (
    MAX_PLUGIN_SOURCE_BYTES,
    PluginRejected,
    _metadata,
    _read_source,
    _sibling_imports,
    _waits_on_sibling,
)
from .parsing.reader import PDFReadError, read_pdf
from .presentation import candidate_summary
from .processing import EXTRACTION_FAILED, extract
from .storage import open_original

PRIVACY_BANNER = (
    "local diagnosis only; this output can contain invoice text and parser source and must "
    "never be pasted into an issue, pull request, comment or CI artifact"
)
DIAGNOSIS_NAMESPACE = "house_bills_parser_diagnosis"
BLOCKING_STAGES = ("read_header", "parse", "configure_sections")
CANDIDATE_FIELDS = (
    ("vendor", "vendor"),
    ("reference", "reference"),
    ("invoice_date", "invoice date"),
    ("due_date", "due date"),
    ("currency", "currency"),
    ("net", "net"),
    ("vat", "vat"),
    ("rounding", "rounding"),
    ("total", "total"),
    ("amount_due", "amount due"),
)


class Refused(Exception):
    """A request the configured directory cannot satisfy and no loader code describes."""


@dataclass
class SourceTrial:
    """One diagnostic run of one source; nothing about it was recorded."""

    label: str
    attempt: dict | None
    vendor: dict
    matches: list
    routing: dict
    candidate: object
    error: str
    pages: list
    directory: str
    plugin_set_digest: str
    host_implementation: str
    diagnostic_failures: list


class Explanation(NamedTuple):
    """One file's load outcome: its identity, or the loader's code with cause and fix."""

    directory: str
    filename: str
    identity: object
    code: str
    cause: str
    fix: str
    traceback: str = ""


class LoadRaised(Exception):
    """The file raised while being executed; the message carries the local traceback."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


def direct_child(directory, name):
    """Resolve one direct child of the parser directory, bounded as the loader bounds it."""
    text = str(name or "").strip()
    separated = any(part in text for part in ("/", "\\"))
    if not text or text == "." or ".." in text or separated:
        raise PluginRejected("invalid_filename")
    root = str(directory or "").strip()
    if not root:
        raise PluginRejected("directory_missing")
    path = Path(root) / text
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise Refused("no such file in the parser directory") from None
    except OSError:
        raise PluginRejected("unreadable") from None
    if stat.S_ISLNK(info.st_mode):
        raise PluginRejected("symlink")
    if not stat.S_ISREG(info.st_mode):
        raise PluginRejected("not_regular")
    if info.st_size > MAX_PLUGIN_SOURCE_BYTES:
        raise PluginRejected("too_large")
    return path


def try_source(*, document_id=None, pdf_path=None):
    """Run the routing for one source and report it; nothing is created or updated."""
    document = Document.objects.filter(pk=document_id).first() if document_id else None
    pages, read_error = _read_pages(document_id, pdf_path, document)
    extraction = extract(pages, read_error=read_error)
    routing = extraction.routing
    # "routed" is a family ingestion offered to the matchers, which includes the
    # unknown-vendor fallback over every installed family, not only the vendor's selection.
    routed = set(routing["families_considered"])
    found, diagnostic_failures = _diagnostic_matches(pages)
    matches = [
        {**registry.parser_identity(parser), "routed": parser.FAMILY in routed} for parser in found
    ]
    attempt = _latest_attempt(document)
    return SourceTrial(
        label=_label(document_id, document, pdf_path),
        attempt=_attempt_report(attempt),
        vendor=_vendor_report(extraction, attempt),
        matches=matches,
        routing=routing,
        candidate=extraction.candidate,
        error=extraction.error,
        pages=pages,
        directory=str(registry.status().directory or ""),
        plugin_set_digest=routing["plugin_set_digest"],
        host_implementation=routing["host_implementation"],
        diagnostic_failures=diagnostic_failures,
    )


def _diagnostic_matches(pages):
    """The all-families pass and its failures, which `extract()` has already drained."""
    registry.begin_document()
    try:
        found = registry.match_layouts([list(page) for page in pages], list(registry.layouts()))
        return found, registry.take_failures()
    finally:
        registry.take_failures()


def _dropped(pending, name):
    """Record and drop a sibling the loader would reject, so importers may tolerate it."""
    del pending[name]


def _clear_diagnosis():
    """Drop every module this diagnosis registered, so a later run sees no leftover sibling."""
    for name in [name for name in sys.modules if name.split(".")[0] == DIAGNOSIS_NAMESPACE]:
        sys.modules.pop(name, None)


def explain_file(directory, filename):
    """Load one configured-directory file; return its identity or its rejection code."""
    path = direct_child(directory, filename)
    # Discovery only ever looks at *.py, so any other file is not a parser at all.
    if path.suffix != ".py" or not plugins.STEM_PATTERN.fullmatch(path.stem):
        raise PluginRejected("invalid_filename")
    root = str(path.parent)
    try:
        try:
            source = _read_source(root, path.name)
        except OSError:
            raise PluginRejected("unreadable") from None
        module = _diagnosed(root, path.stem, source)
        identity = ("", "", "") if path.stem.startswith("_") else _metadata(module)
    except LoadRaised as exc:
        return Explanation(
            str(directory),
            path.name,
            None,
            "import_failed",
            cause("import_failed"),
            fix("import_failed"),
            exc.detail,
        )
    except PluginRejected as exc:
        return Explanation(
            str(directory), path.name, None, exc.code, cause(exc.code), fix(exc.code)
        )
    finally:
        # A leftover module would satisfy a later sibling import and report a false success.
        _clear_diagnosis()
    return Explanation(str(directory), path.name, identity, "", "", "")


def _read_pages(document_id, pdf_path, document):
    """Read one source with the reader and the read-error wording document processing uses."""
    if document_id is not None:
        if document is None:
            return [], "Document does not exist."
        try:
            handle, _ = open_original(document_id)
            with handle:
                return read_pdf(handle), ""
        except Document.DoesNotExist:
            return [], "Document does not exist."
        except PDFReadError as exc:
            return exc.pages, str(exc)
        except OSError, ValidationError:
            return [], "Original is unavailable or its checksum does not match. Retry storage."
    try:
        return read_pdf(pdf_path), ""
    except PDFReadError as exc:
        return exc.pages, str(exc)


def _label(document_id, document, pdf_path):
    if document_id is None:
        return str(pdf_path)
    name = (document.original_filename if document else "") or "no original"
    return f"document {document_id} ({name})"


def _latest_attempt(document):
    """The recorded latest attempt, read only: no attempt row is created here."""
    if document is None:
        return None
    return document.extractions.order_by("-revision").first()


def _attempt_report(attempt):
    if attempt is None:
        return None
    return {
        "revision": attempt.revision,
        "state": attempt.get_state_display(),
        "error": attempt.error,
        "created_at": attempt.created_at.isoformat(timespec="seconds"),
    }


def _vendor_report(extraction, attempt):
    """The vendor this run recognized, the one an attempt recorded and the evidence found."""
    routing, _ = recorded_routing(attempt)
    vendor_id = routing.get("vendor_id")
    vendor = Vendor.objects.filter(pk=vendor_id).first() if type(vendor_id) is int else None
    recognized = extraction.vendor
    return {
        "recognized": recognized.name if recognized else "",
        "recorded": vendor.name if vendor else "",
        "identifiers": [
            (identifier["kind"], identifier["value"])
            for identifier in extraction.routing["issuer_identifiers"]
        ],
    }


def _diagnosed(directory, stem, source):
    """Execute one snapshot under a namespace of our own, with the loader's own rules.

    ``_execute``/``_register_namespace`` hardcode ``PLUGIN_NAMESPACE``, so the namespace
    name and the sibling retry loop are the only logic restated here; the sibling set and
    every rejection code come from the loader's helpers. The namespace is registered under
    its own name, so it can neither satisfy nor shadow the registry, and ``explain_file``
    clears it once the verdict is read, so a later diagnosis cannot borrow a stale sibling.
    """
    namespace = types.ModuleType(DIAGNOSIS_NAMESPACE)
    namespace.__path__ = []
    sys.modules[DIAGNOSIS_NAMESPACE] = namespace
    pending, queue, target = {stem: source}, [stem], None
    while queue:
        for name in _sibling_imports(pending[queue.pop()]):
            if name in pending:
                continue
            try:
                pending[name] = _read_source(directory, f"{name}.py")
            except OSError, PluginRejected:
                continue
            queue.append(name)
    while pending:
        progress = False
        for name in sorted(pending):
            requested = name == stem
            module = types.ModuleType(f"{DIAGNOSIS_NAMESPACE}.{name}")
            module.__file__ = os.path.join(directory, f"{name}.py")
            module.__package__ = DIAGNOSIS_NAMESPACE
            sys.modules[module.__name__] = module
            try:
                exec(compile(pending[name], module.__file__, "exec"), module.__dict__)
            except ImportError as exc:
                sys.modules.pop(module.__name__, None)
                if _waits_on_sibling(exc) or DIAGNOSIS_NAMESPACE in str(exc):
                    continue
                if requested:
                    raise LoadRaised(traceback.format_exc()) from None
                _dropped(pending, name)
                progress = True
                continue
            except Exception:
                sys.modules.pop(module.__name__, None)
                if requested:
                    raise LoadRaised(traceback.format_exc()) from None
                # Discovery records a broken sibling and keeps loading the rest, so a
                # layout that tolerates a failed optional import must still load here.
                _dropped(pending, name)
                progress = True
                continue
            if not name.startswith("_"):
                try:
                    _metadata(module)
                except PluginRejected:
                    # The loader rejects a sibling with invalid metadata too, and every
                    # module importing it then fails; exposing it first would report a
                    # layout as loaded that discovery refuses. The requested file keeps
                    # its own code, which is the one discovery reports for that file.
                    sys.modules.pop(module.__name__, None)
                    _dropped(pending, name)
                    progress = True
                    if requested:
                        raise
                    continue
            setattr(namespace, name, module)
            target = module if name == stem else target
            del pending[name]
            progress = True
        if not progress:
            raise PluginRejected("import_failed")
    if target is None:
        raise PluginRejected("import_failed")
    return target


def succeeded(trial):
    """Exit-status rule: one unique parser selected and parsed without a blocking failure.

    A candidate that only needs review still counts as parsed, and an unknown vendor that
    falls back to every installed family counts as routed, because ingestion parses it.
    """
    routing = trial.routing
    if not routing["selected_parser"] or trial.error == EXTRACTION_FAILED:
        return False
    return not any(failure["stage"] in BLOCKING_STAGES for failure in routing["failures"])


def all_succeeded(trials):
    return all(succeeded(trial) for trial in trials)


def _short(value):
    text = value if isinstance(value, str) else ""
    return text[:SHORT_FINGERPRINT] or "unavailable"


def header_lines(trial):
    """One line: the configured directory and the identities a recorded attempt carries."""
    return [
        f"directory\t{trial.directory or '(not configured)'}"
        f"\tapp\t{trial.routing['app_version']}"
        f"\tplugin-set\t{_short(trial.plugin_set_digest)}"
        f"\thost\t{_short(trial.host_implementation)}"
    ]


def directory_lines(directory):
    return [f"directory\t{directory or '(not configured)'}"]


def privacy_lines():
    return [f"privacy\t{PRIVACY_BANNER}"]


def refusal_message(directory, filename, code):
    """A refusal as one line: the code plus the table's cause and fix."""
    return f"{directory or '(not configured)'}/{filename}: {code}: {cause(code)} Fix: {fix(code)}"


def source_lines(trial):
    return [
        f"source\t{trial.label}",
        *_attempt_lines(trial.attempt),
        *_vendor_lines(trial.vendor),
        *_match_lines(trial),
        *_routing_lines(trial),
        *_selected_lines(trial.routing),
        *_candidate_lines(trial),
    ]


def _attempt_lines(attempt):
    if attempt is None:
        return ["attempt\tnone"]
    return [
        f"attempt\t{attempt['revision']}\t{attempt['state']}"
        f"\t{attempt['created_at']}\t{attempt['error'] or 'none'}"
    ]


def _vendor_lines(vendor):
    rows = [f"vendor\trecognized\t{vendor['recognized'] or 'unknown vendor'}"]
    rows.append(f"vendor\trecorded\t{vendor['recorded'] or 'none'}")
    rows.extend(f"issuer\t{kind}\t{value}" for kind, value in vendor["identifiers"])
    if not vendor["identifiers"]:
        rows.append("issuer\tnone")
    return rows


def _match_lines(trial):
    routing = trial.routing
    rows = [
        f"match\t{match['filename'] or match['family']}\t{match['family']}"
        f"\t{match['version']}\t{match['revision']}"
        f"\t{'routed' if match['routed'] else 'not routed'}"
        for match in trial.matches
    ]
    if not rows:
        rows.append("match\tnone")
    rows.append(f"families\tconsidered\t{','.join(routing['families_considered']) or 'none'}")
    rows.append(f"families\tselected\t{','.join(routing['families_selected']) or 'none'}")
    if routing["vendor_id"] and not routing["families_selected"]:
        rows.append(
            "warning\tthe recognized vendor has no invoice formats selected, so no parser "
            "was offered; select a format for the vendor"
        )
    elif not routing["vendor_id"]:
        rows.append(
            "warning\tno vendor was recognized, so every installed family was considered and "
            "the fallback routes any match; add the vendor's issuer identifiers to route it "
            "explicitly"
        )
    return rows


def _failure_rows(prefix, failures):
    """One row per matcher failure, with the cause and fix the shared table carries."""
    return [
        f"{prefix}\t{failure['parser']['filename'] or failure['parser']['family']}"
        f"\t{failure['stage']}\t{failure['code']}"
        f"\t{cause(failure['code']) or 'unknown code'}\t{fix(failure['code']) or 'unknown code'}"
        for failure in failures
    ]


def _routing_lines(trial):
    routing = trial.routing
    rows = _failure_rows("failure", routing["failures"])
    rows.extend(
        f"plugin-error\t{error['filename'] or 'directory'}\t{error['code']}"
        f"\t{cause(error['code']) or 'unknown code'}\t{fix(error['code']) or 'unknown code'}"
        for error in routing["plugin_errors"]
    )
    # The all-families pass records its own failures: a raising matcher outside the vendor's
    # selection would otherwise vanish from the report exactly when it matters.
    rows.extend(_failure_rows("failure-diagnosis", trial.diagnostic_failures))
    return rows or ["failures\tnone"]


def _selected_lines(routing):
    selected = routing["selected_parser"]
    if not selected:
        return ["selected\tnone"]
    return [
        f"selected\t{selected['filename'] or selected['family']}\t{selected['family']}"
        f"\t{selected['version']}\t{selected['revision']}"
    ]


def _payload(trial):
    payload = trial.candidate.to_dict()
    payload["routing"] = trial.routing
    return payload


def _candidate_lines(trial):
    summary = candidate_summary(_payload(trial))
    rows = [f"value\t{label}\t{summary[key]}" for key, label in CANDIDATE_FIELDS]
    rows.extend(
        f"section\t{section['property']}\t{section['service']}\t{section['category']}"
        f"\t{section['subcategory']}\t{section['gross']}\t{section['start']}"
        f"\t{section['final_day']}"
        for section in summary["sections"]
    )
    rows.extend(
        f"usage\t{usage['property']}\t{usage['utility']}\t{usage['quantity']}\t{usage['unit']}"
        f"\t{usage['start']}\t{usage['final_day']}\t{usage['basis']}"
        for usage in summary["usages"]
    )
    rows.extend(f"issue\t{issue}" for issue in summary["issues"])
    return rows


def line_rows(trial, *, grep="", max_lines=200):
    """The evidence this run read: page, box and text, filtered on text and capped."""
    lines = [line for page in trial.pages for line in page]
    needle = str(grep or "").casefold()
    kept = [line for line in lines if needle in line.text.casefold()] if needle else lines
    shown = kept[:max_lines]
    rows = [f"evidence\t{line.page}\t{_bbox(line)}\t{line.text}" for line in shown]
    rows.append(
        f"evidence-lines\ttotal\t{len(lines)}\tfiltered-out\t{len(lines) - len(kept)}"
        f"\tshown\t{len(shown)}\ttruncated\t{len(kept) - len(shown)}"
    )
    return rows


def _bbox(line):
    return ",".join(f"{value:.3f}" for value in line.bbox)


def json_text(trial):
    """The candidate dict plus routing; a local debugging aid, not a contract."""
    return json.dumps(_payload(trial), indent=2, sort_keys=True, ensure_ascii=False)


def closing_lines():
    return ["written\tnone\tno attempt row and no document state change; re-parse to record one"]


def explanation_lines(explanation):
    rows = [f"file\t{explanation.filename}"]
    if explanation.traceback:
        rows.extend(f"traceback\t{line}" for line in explanation.traceback.rstrip().splitlines())
    if explanation.identity is None:
        return [
            *rows,
            f"rejected\t{explanation.code}",
            f"cause\t{explanation.cause or 'unknown code'}",
            f"fix\t{explanation.fix or 'unknown code'}",
        ]
    family, version, revision = explanation.identity
    if not family:
        return [*rows, "loaded\tsupport module; no layout metadata"]
    return [*rows, f"loaded\t{family}\t{version}\t{revision}"]
