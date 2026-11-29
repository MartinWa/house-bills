"""Behaviour of the two local authoring commands: parser_try and parser_explain."""

import io
import json
import os
import sys

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from bills import parser_authoring
from bills.models import (
    Document,
    ExtractionAttempt,
    Vendor,
    VendorIssuerIdentifier,
    VendorLayoutFamily,
)
from bills.parser_codes import cause, fix
from bills.parsing import plugins, registry
from bills.parsing.registry import host_implementation_digest, parser_set_digest
from tests.synthetic import write_pdf
from tests.test_parsers_plugins import (
    ISSUER,
    SIBLING_PLUGIN,
    configure_vendor,
    install,
    pages,
    plugin_source,
    upload,
)

pytestmark = pytest.mark.django_db(transaction=True)
UNKNOWN_ISSUER = "SE000000999999"
CLOSING = "written\tnone\tno attempt row and no document state change; re-parse to record one"


@pytest.fixture(autouse=True)
def originals(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "originals"


def run(command, *args, **options):
    """Run one command with captured stdout; return its text and any CommandError."""
    output = io.StringIO()
    try:
        call_command(command, *args, stdout=output, **options)
    except CommandError as error:
        return output.getvalue(), error
    return output.getvalue(), None


def rows(output, prefix):
    """The printed lines that start with one row prefix."""
    return [line for line in output.splitlines() if line.startswith(prefix)]


def left_edge(output):
    """The first evidence row's left box edge: a value in the box, never in the text."""
    return rows(output, "evidence\t")[0].split("\t")[2].split(",")[0]


def add_parser(settings, tmp_path, family, name, extra=""):
    """Add a second synthetic parser beside the one install() wrote, then reload."""
    directory = tmp_path / "parsers"
    (directory / name).write_text(plugin_source(family=family, extra=extra), encoding="utf-8")
    settings.HOUSE_BILLS_PARSER_PLUGINS = str(directory)
    registry.reset()
    return directory


def configure_vendor_without_formats():
    """A recognized vendor that selects no invoice format, so no parser is offered."""
    vendor = Vendor.objects.create(name="Synthetic Open Utility", slug="open-utility")
    VendorIssuerIdentifier.objects.create(vendor=vendor, kind="vat", value=ISSUER)
    return vendor


def configure_vendor_without_property():
    """A recognized vendor with the format selected and no property for the contract."""
    vendor = Vendor.objects.create(name="Synthetic Unmapped Utility", slug="unmapped-utility")
    VendorIssuerIdentifier.objects.create(vendor=vendor, kind="vat", value=ISSUER)
    VendorLayoutFamily.objects.create(vendor=vendor, family="plugin_synthetic")
    return vendor


def pages_with_issuer():
    """The synthetic page list upload() writes, with its cover identifier line."""
    return [[*pages()[0], f"VAT-nr: {ISSUER}"]]


def reported(output):
    """The selected parser and candidate rows, in printed order."""
    return [
        line
        for line in output.splitlines()
        if line.startswith(("selected\t", "value\t", "section\t", "usage\t", "issue\t"))
    ]


def test_try_selects_the_one_matching_parser_and_prints_its_candidate(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    assert rows(output, "selected\t") == ["selected\tsynthetic_plugin.py\tplugin_synthetic\tv1\t1"]
    assert rows(output, "match\t") == [
        "match\tsynthetic_plugin.py\tplugin_synthetic\tv1\t1\trouted"
    ]
    assert rows(output, "failures\t") == ["failures\tnone"]
    assert rows(output, "value\tvendor\t") == ["value\tvendor\tSynthetic Plugin Utility"]
    assert rows(output, "value\treference\t") == ["value\treference\t123456"]
    assert [row.split("\t")[1] for row in rows(output, "section\t")] == ["Plugin House"]
    usages = rows(output, "usage\t")
    assert len(usages) == 1
    fields = usages[0].split("\t")
    assert fields[1] == "Plugin House" and fields[3] == "10,000" and fields[4] == "m³"
    assert output.splitlines()[-1] == CLOSING


def test_try_reports_both_matching_parsers_and_exits_non_zero(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    add_parser(settings, tmp_path, "plugin_other", "other_plugin.py")
    vendor, _ = configure_vendor()
    VendorLayoutFamily.objects.create(vendor=vendor, family="plugin_other")
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert isinstance(error, CommandError)
    assert str(error) == "At least one source was not uniquely routed and parsed."
    matches = rows(output, "match\t")
    assert len(matches) == 2
    assert {match.split("\t")[2] for match in matches} == {"plugin_other", "plugin_synthetic"}
    assert rows(output, "selected\t") == ["selected\tnone"]
    issues = rows(output, "issue\t")
    assert len(issues) == 1
    assert "Invoice layout is ambiguous." in issues[0]
    assert "plugin_other/v1" in issues[0] and "plugin_synthetic/v1" in issues[0]
    selected_families = rows(output, "families\tselected\t")[0].split("\t")[2]
    assert set(selected_families.split(",")) == {"plugin_other", "plugin_synthetic"}


def test_try_prints_every_source_when_one_is_clean_and_one_is_ambiguous(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    other = plugin_source(family="plugin_other").replace(
        '"Synthetic plugin invoice"', '"Second synthetic invoice"'
    )
    (tmp_path / "parsers" / "other_plugin.py").write_text(other, encoding="utf-8")
    registry.reset()
    vendor, _ = configure_vendor()
    VendorLayoutFamily.objects.create(vendor=vendor, family="plugin_other")
    document, _, _ = upload(tmp_path, pages())
    ambiguous_pages = [list(page) for page in pages()]
    ambiguous_pages[0].extend(["Second synthetic invoice", f"VAT-nr: {ISSUER}"])
    ambiguous = write_pdf(tmp_path / "ambiguous.pdf", ambiguous_pages)
    output, error = run("parser_try", document=[document.pk], pdf=[str(ambiguous)])
    assert isinstance(error, CommandError)
    assert str(error) == "At least one source was not uniquely routed and parsed."
    assert f"source\tdocument {document.pk} (plugin.pdf)" in output
    assert f"source\t{ambiguous}" in output
    clean, second = output.split("source\t")[1:]
    assert rows(clean, "selected\t") == ["selected\tsynthetic_plugin.py\tplugin_synthetic\tv1\t1"]
    assert rows(second, "selected\t") == ["selected\tnone"]
    assert "Invoice layout is ambiguous." in rows(second, "issue\t")[0]
    assert len(rows(clean, "value\t")) == 10 and len(rows(second, "value\t")) == 10
    assert output.strip().splitlines()[-1] == CLOSING


def test_try_succeeds_when_the_only_problem_is_review_issues(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor_without_property()
    document, attempt, _ = upload(tmp_path, pages())
    assert attempt.candidate["issues"] == ["Missing property mapping in section_01"]
    assert not attempt.error
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    assert rows(output, "issue\t") == ["issue\tMissing property mapping in section_01"]
    assert rows(output, "selected\t")[0].startswith("selected\tsynthetic_plugin.py\t")


def test_try_records_a_raising_matcher_without_hiding_the_other_parser(settings, tmp_path):
    raising = "def matches(pages):\n    raise RuntimeError('synthetic-matcher')\n"
    install(settings, tmp_path, plugin_source())
    add_parser(settings, tmp_path, "plugin_raising", "raising_plugin.py", extra=raising)
    vendor, _ = configure_vendor()
    VendorLayoutFamily.objects.create(vendor=vendor, family="plugin_raising")
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    (row,) = rows(output, "failure\t")
    fields = row.split("\t")
    assert fields[:4] == ["failure", "raising_plugin.py", "matches", "exception"]
    assert fields[4:] == [cause("exception"), fix("exception")]
    assert [match.split("\t")[2] for match in rows(output, "match\t")] == ["plugin_synthetic"]
    assert rows(output, "selected\t") == ["selected\tsynthetic_plugin.py\tplugin_synthetic\tv1\t1"]
    assert "synthetic-matcher" not in output


def test_try_warns_when_the_recognized_vendor_selects_no_formats(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor_without_formats()
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert isinstance(error, CommandError)
    assert rows(output, "warning\t") == [
        "warning\tthe recognized vendor has no invoice formats selected, so no parser was "
        "offered; select a format for the vendor"
    ]
    assert [match.split("\t")[5] for match in rows(output, "match\t")] == ["not routed"]
    assert rows(output, "families\tselected\t") == ["families\tselected\tnone"]
    assert rows(output, "families\tconsidered\t") == ["families\tconsidered\tnone"]
    assert rows(output, "selected\t") == ["selected\tnone"]


def test_try_falls_back_to_every_installed_family_for_an_unknown_vendor(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    add_parser(settings, tmp_path, "plugin_other", "other_plugin.py")
    document, _, _ = upload(tmp_path, pages(), issuer=UNKNOWN_ISSUER)
    output, error = run("parser_try", document=[document.pk])
    assert isinstance(error, CommandError)
    assert rows(output, "vendor\trecognized\t") == ["vendor\trecognized\tunknown vendor"]
    assert rows(output, "vendor\trecorded\t") == ["vendor\trecorded\tnone"]
    assert rows(output, "issuer\t") == [f"issuer\tvat\t{UNKNOWN_ISSUER}"]
    considered = rows(output, "families\tconsidered\t")[0].split("\t")[2]
    assert set(considered.split(",")) == {"plugin_other", "plugin_synthetic"}
    assert rows(output, "families\tselected\t") == ["families\tselected\tnone"]
    assert "no vendor was recognized" in rows(output, "warning\t")[0]


def test_try_header_matches_the_registry_directory_and_digests(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    header = rows(output, "directory\t")
    assert len(header) == 1
    assert f"directory\t{registry.status().directory}" in header[0]
    assert f"app\t{settings.APP_VERSION}" in header[0]
    assert f"plugin-set\t{parser_set_digest(settings.APP_VERSION)[:8]}" in header[0]
    assert f"host\t{host_implementation_digest()[:8]}" in header[0]


def test_try_prints_the_latest_recorded_attempt(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    attempt = document.extractions.order_by("-revision").first()
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    assert rows(output, "attempt\t") == [
        f"attempt\t{attempt.revision}\t{attempt.get_state_display()}\t"
        f"{attempt.created_at.isoformat(timespec='seconds')}\t{attempt.error or 'none'}"
    ]


def test_try_lines_filters_on_text_ignoring_case_and_reports_truncation(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    full, error = run("parser_try", document=[document.pk], lines=True)
    assert error is None
    total = len(rows(full, "evidence\t"))
    assert total >= 3
    assert f"evidence-lines\ttotal\t{total}\tfiltered-out\t0\tshown\t{total}\ttruncated\t0" in full
    filtered, error = run("parser_try", document=[document.pk], lines=True, grep="VATTEN")
    assert error is None
    kept = rows(filtered, "evidence\t")
    assert len(kept) == 1
    assert "Vatten avtal 777" in kept[0] and kept[0].startswith("evidence\t1\t")
    assert (
        f"evidence-lines\ttotal\t{total}\tfiltered-out\t{total - 1}\tshown\t1\ttruncated\t0"
        in filtered
    )
    boxed, error = run("parser_try", document=[document.pk], lines=True, grep=left_edge(full))
    assert error is None
    assert rows(boxed, "evidence\t") == []
    summary = f"evidence-lines\ttotal\t{total}\tfiltered-out\t{total}\tshown\t0\ttruncated\t0"
    assert summary in boxed
    capped, error = run("parser_try", document=[document.pk], lines=True, max_lines=2)
    assert error is None
    assert len(rows(capped, "evidence\t")) == 2
    assert (
        f"evidence-lines\ttotal\t{total}\tfiltered-out\t0\tshown\t2\ttruncated\t{total - 2}"
        in capped
    )


def test_try_json_option_prints_parsable_json(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk], json=True)
    assert error is None
    printed = output.splitlines()
    start = printed.index("{")
    end = printed.index("}", start)
    payload = json.loads("\n".join(printed[start : end + 1]))
    assert payload["reference"] == "123456"
    assert payload["routing"]["selected_parser"]["family"] == "plugin_synthetic"
    assert payload["routing"]["failures"] == []


def test_try_creates_no_attempt_row_and_leaves_the_document_unchanged(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    before = (document.state, document.extraction_revision, ExtractionAttempt.objects.count())
    output, error = run("parser_try", document=[document.pk], lines=True, json=True)
    document.refresh_from_db()
    assert error is None
    assert (document.state, document.extraction_revision, ExtractionAttempt.objects.count()) == (
        before
    )
    assert Document.objects.count() == 1
    assert output.strip().splitlines()[-1] == CLOSING


def test_try_reads_the_same_pdf_from_a_path_and_from_the_stored_original(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    pdf = write_pdf(tmp_path / "plugin.pdf", pages_with_issuer())
    from_path, error = run("parser_try", pdf=[str(pdf)])
    assert error is None
    assert Document.objects.count() == 0 and ExtractionAttempt.objects.count() == 0
    assert f"source\t{pdf}" in from_path
    assert rows(from_path, "attempt\t") == ["attempt\tnone"]
    document, _, _ = upload(tmp_path, pages())
    from_document, error = run("parser_try", document=[document.pk])
    assert error is None
    assert reported(from_path) == reported(from_document)
    assert rows(from_document, "selected\t")[0].startswith("selected\tsynthetic_plugin.py\t")


def test_explain_prints_the_identity_of_a_valid_file(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "_shared.py").write_text('MARKER = "Synthetic"\n', encoding="utf-8")
    registry.reset()
    output, error = run("parser_explain", "synthetic_plugin.py")
    assert error is None
    assert rows(output, "directory\t") == [f"directory\t{settings.HOUSE_BILLS_PARSER_PLUGINS}"]
    assert rows(output, "privacy\t") == [f"privacy\t{parser_authoring.PRIVACY_BANNER}"]
    assert rows(output, "file\t") == ["file\tsynthetic_plugin.py"]
    assert rows(output, "loaded\t") == ["loaded\tplugin_synthetic\tv1\t1"]
    support, error = run("parser_explain", "_shared.py")
    assert error is None
    assert rows(support, "file\t") == ["file\t_shared.py"]
    assert rows(support, "loaded\t") == ["loaded\tsupport module; no layout metadata"]


def test_explain_prints_the_code_with_cause_and_fix_for_broken_files(settings, tmp_path):
    # A rejected file explains itself and exits non-zero, the way parsers --check fails the
    # same directory; only a file that loads exits zero (the previous test).
    directory = install(settings, tmp_path, plugin_source())
    (directory / "syntax_error.py").write_text("def broken(:\n", encoding="utf-8")
    (directory / "missing_sibling.py").write_text(SIBLING_PLUGIN, encoding="utf-8")
    for name in ("syntax_error.py", "missing_sibling.py"):
        output, error = run("parser_explain", name)
        assert isinstance(error, CommandError)
        assert rows(output, "file\t") == [f"file\t{name}"]
        assert rows(output, "rejected\t") == ["rejected\timport_failed"]
        assert rows(output, "cause\t") == [f"cause\t{cause('import_failed')}"]
        assert rows(output, "fix\t") == [f"fix\t{fix('import_failed')}"]


def test_explain_prints_a_local_traceback_when_the_file_raised(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "syntax_error.py").write_text("def broken(:\n", encoding="utf-8")
    output, error = run("parser_explain", "syntax_error.py")
    assert isinstance(error, CommandError)
    assert any("SyntaxError" in line for line in rows(output, "traceback\t"))


def test_explain_refuses_names_a_link_a_pipe_and_a_file_outside_the_directory(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    (tmp_path / "outside.py").write_text(plugin_source(), encoding="utf-8")
    (directory / "linked.py").symlink_to(tmp_path / "outside.py")
    os.mkfifo(directory / "pipe.py")
    for name, code in (
        ("../outside.py", "invalid_filename"),
        ("linked.py", "symlink"),
        ("pipe.py", "not_regular"),
    ):
        output, error = run("parser_explain", name)
        assert isinstance(error, CommandError)
        assert f"{name}: {code}: " in str(error)
        assert cause(code) in str(error) and fix(code) in str(error)
        assert rows(output, "file\t") == []
        assert rows(output, "privacy\t") == [f"privacy\t{parser_authoring.PRIVACY_BANNER}"]
    output, error = run("parser_explain", "outside.py")
    assert isinstance(error, CommandError)
    assert str(error) == (
        f"{tmp_path / 'parsers'}/outside.py: no such file in the parser directory"
    )
    assert rows(output, "file\t") == []


def test_explain_leaves_the_registry_cache_and_the_installed_set_untouched(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    before = [(parser.FAMILY, parser.VERSION) for parser in registry.parsers()]
    output, error = run("parser_explain", "synthetic_plugin.py")
    assert error is None
    assert rows(output, "loaded\t") == ["loaded\tplugin_synthetic\tv1\t1"]
    diagnosed = f"{parser_authoring.DIAGNOSIS_NAMESPACE}.synthetic_plugin"
    assert diagnosed not in sys.modules
    assert parser_authoring.DIAGNOSIS_NAMESPACE not in sys.modules
    assert [(parser.FAMILY, parser.VERSION) for parser in registry.parsers()] == before
    registry.reset()
    assert f"{plugins.PLUGIN_NAMESPACE}.synthetic_plugin" not in sys.modules
    assert [(parser.FAMILY, parser.VERSION) for parser in registry.parsers()] == before


SIBLING_LAYOUT = """\"\"\"Synthetic layout importing a sibling that declares no metadata.\"\"\"

from bills.parsing import api

from .helper import VALUE

API_VERSION = 1
FAMILY = "plugin_sibling_user"
VERSION = "v1"
REVISION = "1"


def matches(pages):
    return VALUE == 1


def parse(pages, *, candidate=None):
    return candidate
"""


def test_explain_reports_a_sibling_the_loader_rejects_instead_of_loading(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (directory / "user_plugin.py").write_text(SIBLING_LAYOUT, encoding="utf-8")
    output, error = run("parser_explain", "user_plugin.py")
    assert isinstance(error, CommandError)
    assert rows(output, "rejected\t") == ["rejected\timport_failed"]
    assert not rows(output, "loaded\t")
    registry.reset()
    rejected = [(error.filename, error.code) for error in registry.status().errors]
    assert ("user_plugin.py", "import_failed") in rejected


def test_try_labels_the_unknown_vendor_fallback_as_routed(settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    document, _, _ = upload(tmp_path, pages(), issuer=UNKNOWN_ISSUER)
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    assert [row.split("\t")[-1] for row in rows(output, "match\t")] == ["routed"]
    assert rows(output, "selected\t")[0].startswith("selected\tsynthetic_plugin.py")
    assert "fallback routes any match" in rows(output, "warning\t")[0]


def test_try_reports_failures_from_the_all_families_pass(settings, tmp_path):
    raising = "def matches(pages):\n    raise RuntimeError('synthetic-matcher')\n"
    install(settings, tmp_path, plugin_source())
    add_parser(settings, tmp_path, "plugin_raising", "raising_plugin.py", extra=raising)
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    output, error = run("parser_try", document=[document.pk])
    assert error is None
    assert rows(output, "failure\t") == []
    assert rows(output, "failure-diagnosis\t") == [
        f"failure-diagnosis\traising_plugin.py\tmatches\texception"
        f"\t{cause('exception')}\t{fix('exception')}"
    ]


def test_explain_refuses_a_file_discovery_would_never_load(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "notes.txt").write_text(plugin_source(), encoding="utf-8")
    output, error = run("parser_explain", "notes.txt")
    assert isinstance(error, CommandError)
    assert "invalid_filename" in str(error)


def test_explain_reports_an_unreadable_file_as_unreadable(settings, tmp_path):
    directory = install(settings, tmp_path, plugin_source())
    target = directory / "locked.py"
    target.write_text(plugin_source(family="plugin_locked"), encoding="utf-8")
    target.chmod(0o000)
    try:
        output, error = run("parser_explain", "locked.py")
    finally:
        target.chmod(0o600)
    assert isinstance(error, CommandError)
    assert rows(output, "rejected\t") == ["rejected\tunreadable"]


OPTIONAL_LAYOUT = """\"\"\"Synthetic layout tolerating a broken optional sibling.\"\"\"

from bills.parsing import api

API_VERSION = 1
FAMILY = "plugin_optional"
VERSION = "v1"
REVISION = "1"


def matches(pages):
    try:
        from .optional_helper import VALUE
    except ImportError:
        return any(
            "Synthetic plugin invoice" in api.text(line) for page in pages for line in page
        )
    return VALUE


def parse(pages, *, candidate=None):
    return candidate
"""


def test_explain_keeps_the_code_when_the_requested_file_is_rejected(settings, tmp_path):
    source = plugin_source().replace("API_VERSION = 1", "API_VERSION = 2")
    install(settings, tmp_path, source)
    output, error = run("parser_explain", "synthetic_plugin.py")
    assert isinstance(error, CommandError)
    assert rows(output, "rejected\t") == ["rejected\tapi_version_mismatch"]
    registry.reset()
    rejected = [(item.filename, item.code) for item in registry.status().errors]
    assert ("synthetic_plugin.py", "api_version_mismatch") in rejected


def test_explain_loads_a_layout_that_tolerates_a_broken_optional_sibling(settings, tmp_path):
    directory = install(settings, tmp_path, OPTIONAL_LAYOUT, name="optional_plugin.py")
    (directory / "optional_helper.py").write_text("def broken(:\n", encoding="utf-8")
    output, error = run("parser_explain", "optional_plugin.py")
    assert error is None
    assert rows(output, "loaded\t") == ["loaded\tplugin_optional\tv1\t1"]
    registry.reset()
    assert registry.installed("plugin_optional", "v1") is not None
    rejected = [(item.filename, item.code) for item in registry.status().errors]
    assert ("optional_helper.py", "import_failed") in rejected
