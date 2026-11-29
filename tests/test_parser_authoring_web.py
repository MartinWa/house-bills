"""The browser half of the parser authoring loop: recorded routing and re-parsing.

Every surface here renders what an attempt recorded or repeats an action the application
already performs. Nothing on these pages loads, reloads or executes parser code.
"""

import hashlib
from pathlib import Path

import pytest
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from bills import parser_codes, parser_profiles, presentation
from bills.forms import BulkReparseForm
from bills.models import Document, Vendor, VendorIssuerIdentifier, VendorLayoutFamily
from bills.parsing import registry
from bills.services import record_extraction
from tests.examples import EXAMPLES
from tests.test_parser_authoring import (
    add_parser,
    configure_vendor_without_formats,
)
from tests.test_parsers_plugins import (
    ISSUER,
    configure_vendor,
    install,
    pages,
    plugin_source,
    upload,
)
from tests.test_review import approved

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def originals(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "originals"


@pytest.fixture
def reviewer(client, django_user_model):
    user = django_user_model.objects.create_user("synthetic-routing-reviewer", is_staff=True)
    client.force_login(user)
    return user


def panel(response):
    """The recorded routing panel as rendered, so assertions cannot borrow other blocks."""
    body = response.content.decode()
    assert 'class="recorded-routing"' in body
    start = body.index('class="recorded-routing"')
    return body[start : body.index("</details>", start)]


def recorded_document(*, routing, family="ghost_family", version="v1", revision="1", name="x"):
    """A document whose latest attempt records the given routing without reading a PDF."""
    document = Document.objects.create(
        sha256=hashlib.sha256(name.encode()).hexdigest(), original_filename=f"{name}.pdf"
    )
    record_extraction(
        document.pk,
        layout_family=family,
        layout_version=version,
        parser_revision=revision,
        routing=routing,
        needs_review=True,
    )
    document.refresh_from_db()
    return document


def stale_document(client, settings, tmp_path):
    """A document whose recorded parser is no longer the installed revision."""
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    install(settings, tmp_path, plugin_source(revision="2"))
    return document


def another_document(tmp_path, name="second.pdf"):
    """A second real document: same parser match, different bytes, so no duplicate."""
    document, _, _ = upload(tmp_path, [*pages(), ["Synthetic second page"]], filename=name)
    return document


def test_recorded_routing_panel_marks_the_selected_parser(reviewer, settings, tmp_path, client):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "<strong>Selected</strong>" in body
    assert "Matched but not selected" not in body
    assert "plugin_synthetic" in body
    assert "No format selected on this vendor" not in body
    assert registry.host_implementation_digest()[:8] in body


def test_recorded_routing_panel_shows_an_ambiguous_match(reviewer, settings, tmp_path, client):
    install(settings, tmp_path, plugin_source())
    add_parser(settings, tmp_path, "plugin_synthetic", "second.py")
    (tmp_path / "parsers" / "second.py").write_text(plugin_source(version="v2"), encoding="utf-8")
    registry.reset()
    configure_vendor()
    document, attempt, _ = upload(tmp_path, pages())

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert attempt.candidate["routing"]["selected_parser"] is None
    assert body.count("Matched but not selected") == 2
    assert "<strong>Selected</strong>" not in body


def test_recorded_routing_panel_explains_a_vendor_without_a_format(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    vendor = configure_vendor_without_formats()
    document, _, _ = upload(tmp_path, pages())

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "No format selected on this vendor, so no parser was run." in body
    assert reverse("admin:bills_vendor_change", args=[vendor.pk]) in body
    assert "plugin_synthetic" not in body


def test_recorded_routing_panel_offers_to_create_an_unknown_vendor(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    document, attempt, _ = upload(tmp_path, pages(), issuer="SE000000000000")

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert attempt.candidate["routing"]["vendor_id"] is None
    assert "No vendor was recognized at extraction time" in body
    assert "No vendor carries these identifiers today" in body
    assert reverse("admin:bills_vendor_add") in body
    assert "SE000000000000" in body


def ambiguous_vendor_document(settings, tmp_path):
    """A cover whose identified vendors conflict, as the attempt recorded it."""
    install(settings, tmp_path, plugin_source())
    first, _ = configure_vendor()
    second = Vendor.objects.create(name="Synthetic Second Utility", slug="second-utility")
    identifier = VendorIssuerIdentifier.objects.create(
        vendor=second, kind="vat", value="SE000000999904"
    )
    cover = [*pages()[0], f"VAT-nr: {ISSUER}", "VAT-nr: SE000000999904"]
    document, attempt, _ = upload(tmp_path, [cover], issuer=None)
    return document, attempt, first, identifier


def test_recorded_routing_panel_reports_the_recorded_miss_and_the_current_mappings(
    reviewer, settings, tmp_path, client
):
    document, attempt, first, _ = ambiguous_vendor_document(settings, tmp_path)

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert attempt.error == "Vendor identification is ambiguous."
    assert "No vendor was recognized at extraction time" in body
    assert "Today these identifiers belong to" in body
    assert reverse("admin:bills_vendor_change", args=[first.pk]) in body
    assert "Remove the duplicate mapping" in body
    assert reverse("admin:bills_vendor_add") not in body


def test_recorded_routing_panel_does_not_offer_a_vendor_that_now_exists(
    reviewer, settings, tmp_path, client
):
    # The conflict is resolved after the attempt was recorded: the panel states the
    # recorded miss and the mapping as it stands, and never invites a second vendor.
    document, _, first, identifier = ambiguous_vendor_document(settings, tmp_path)
    identifier.delete()

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "No vendor was recognized at extraction time" in body
    assert reverse("admin:bills_vendor_change", args=[first.pk]) in body
    assert "Select the invoice format on that vendor." in body
    assert "Remove the duplicate mapping" not in body
    assert reverse("admin:bills_vendor_add") not in body


def test_recorded_routing_panel_matches_identifiers_by_kind_and_value(
    reviewer, client, settings, tmp_path
):
    install(settings, tmp_path, plugin_source())
    vendor, _ = configure_vendor()
    host = registry.host_implementation_digest()
    routing = {
        "vendor_id": None,
        "selected_parser": None,
        "layout_matches": [],
        "issuer_identifiers": [{"kind": "organization", "value": ISSUER}],
        "host_implementation": host,
    }
    document = recorded_document(routing=routing, name="wrong-kind")

    body = panel(client.get(f"/documents/{document.pk}/"))

    # A VAT number saved under the organization kind is not a match, exactly as
    # recognition rejects the pairing.
    assert vendor.name not in body
    assert "No vendor carries these identifiers today" in body


def test_recorded_routing_panel_looks_up_every_recorded_identifier(
    reviewer, client, settings, tmp_path
):
    install(settings, tmp_path, plugin_source())
    vendor, _ = configure_vendor()
    host = registry.host_implementation_digest()
    repeated = [{"kind": "vat", "value": f"SE000000999{i:03d}"} for i in range(8)]
    routing = {
        "vendor_id": None,
        "selected_parser": None,
        "layout_matches": [],
        "issuer_identifiers": [*repeated, {"kind": "vat", "value": ISSUER}],
        "host_implementation": host,
    }
    document = recorded_document(routing=routing, name="ninth-identifier")

    body = panel(client.get(f"/documents/{document.pk}/"))

    # The ninth recorded identifier is past the display cap and still finds its vendor.
    assert "Showing 8 of 9 identifiers." in body
    assert vendor.name in body
    assert reverse("admin:bills_vendor_add") not in body


def test_recorded_routing_panel_keeps_a_recognized_vendor_that_was_deleted(
    reviewer, client, settings, tmp_path
):
    install(settings, tmp_path, plugin_source())
    vendor = Vendor.objects.create(name="Synthetic Deleted Utility", slug="deleted-utility")
    host = registry.host_implementation_digest()
    routing = {
        "vendor_id": vendor.pk,
        "selected_parser": None,
        "layout_matches": [],
        "issuer_identifiers": [],
        "host_implementation": host,
    }
    document = recorded_document(routing=routing, name="deleted-vendor")
    vendor_pk = vendor.pk
    vendor.delete()

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert f"Vendor {vendor_pk} was recognized at extraction time" in body
    assert "No vendor was recognized at extraction time" not in body


def test_recorded_routing_panel_renders_a_matcher_failure_with_cause_and_fix(
    reviewer, settings, tmp_path, client
):
    raising = """

def _raising(pages):
    raise ValueError("synthetic matcher failure")


matches = _raising
"""
    install(settings, tmp_path, plugin_source(extra=raising))
    configure_vendor()
    document, attempt, _ = upload(tmp_path, pages())

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert attempt.candidate["routing"]["failures"][0]["code"] == "exception"
    assert escape(parser_codes.cause("exception")) in body
    assert escape(parser_codes.fix("exception")) in body


def test_recorded_routing_panel_renders_a_load_error_with_cause_and_fix(
    reviewer, settings, tmp_path, client
):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "broken.py").write_text(plugin_source(family="Bad"), encoding="utf-8")
    registry.reset()
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "broken.py: invalid_family" in body
    assert escape(parser_codes.cause("invalid_family")) in body
    assert escape(parser_codes.fix("invalid_family")) in body


def test_recorded_routing_panel_reports_a_legacy_attempt(reviewer, client):
    document = Document.objects.create(sha256="1" * 64, original_filename="legacy.pdf")
    record_extraction(
        document.pk,
        layout_family="plugin_synthetic",
        layout_version="v1",
        parser_revision="1",
        routing={"layout_matches": [], "plugin_errors": []},
        needs_review=True,
    )

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "predates recorded routing" in body


def test_recorded_routing_panel_is_absent_without_routing(reviewer, client):
    document = Document.objects.create(sha256="2" * 64, original_filename="older.pdf")
    record_extraction(
        document.pk,
        layout_family="plugin_synthetic",
        layout_version="v1",
        parser_revision="1",
        needs_review=True,
    )

    body = client.get(f"/documents/{document.pk}/").content.decode()

    assert 'class="recorded-routing"' not in body


def test_recorded_routing_panel_caps_a_long_match_list(reviewer, client, settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    identity = registry.parser_identity(registry.parsers()[0])
    routing = {
        "vendor_id": None,
        "selected_parser": identity,
        "layout_matches": [identity] * 30,
        "families_considered": [identity["family"]],
        "families_selected": [],
        "host_implementation": registry.host_implementation_digest(),
    }
    document = recorded_document(routing=routing, name="oversized")

    body = panel(client.get(f"/documents/{document.pk}/"))

    assert "Showing 20 of 30 matches." in body


def test_recorded_routing_panel_is_hidden_from_a_non_staff_session(
    client, django_user_model, settings, tmp_path
):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    client.force_login(django_user_model.objects.create_user("synthetic-plain-routing-viewer"))

    response = client.get(f"/documents/{document.pk}/")
    body = response.content.decode()

    assert response.status_code == 200
    assert 'class="recorded-routing"' not in body
    assert "Recorded routing" not in body
    assert "Extraction source" in body


def test_documents_list_shows_the_parser_state_and_filters_stale_rows(
    reviewer, settings, tmp_path, client
):
    document = stale_document(client, settings, tmp_path)
    Document.objects.filter(pk=document.pk).update(
        state=Document.State.READY, storage_state=Document.StorageState.APPROVED
    )

    everything = client.get("/documents/?processing=").content.decode()
    filtered = client.get(f"/documents/?parser={parser_profiles.STALE}")

    assert "status-stale" in everything
    assert filtered.status_code == 200
    # The only document is approved and done, so the default attention filter would hide
    # it: selecting it here proves the stale filter clears that default.
    assert document.original_filename in filtered.content.decode()
    assert parser_profiles.profile_state(document.extractions.latest("revision"))[0] == (
        parser_profiles.REVISION_CHANGED
    )


def test_documents_list_omits_a_matching_attempt_from_the_stale_filter(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())

    body = client.get("/documents/?processing=").content.decode()
    filtered = client.get(f"/documents/?parser={parser_profiles.STALE}")

    assert "Current" in body
    assert filtered.status_code == 200
    assert "No documents match these filters." in filtered.content.decode()


def test_documents_list_renders_an_empty_parser_cell_without_an_attempt(reviewer, client):
    document = Document.objects.create(sha256="3" * 64, original_filename="no-attempt.pdf")

    body = client.get("/documents/?processing=").content.decode()
    filtered = client.get(f"/documents/?parser={parser_profiles.STALE}")
    name = document.original_filename

    assert name in body
    assert f'<td class="document-name"><a href="/documents/{document.pk}/">{name}</a></td>' in body
    assert "<td>—</td>" in body
    assert filtered.status_code == 200
    assert "No documents match these filters." in filtered.content.decode()


def test_documents_list_parser_column_adds_no_query_per_row(reviewer, settings, tmp_path, client):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    upload(tmp_path, pages())
    with CaptureQueriesContext(connection) as one:
        assert client.get("/documents/?processing=").status_code == 200
    for index in range(4):
        upload(tmp_path, pages(), filename=f"plugin-{index}.pdf")
    with CaptureQueriesContext(connection) as five:
        assert client.get("/documents/?processing=").status_code == 200

    assert len(five) == len(one)


@pytest.mark.parametrize(
    "code",
    [
        parser_profiles.NOT_RECORDED,
        parser_profiles.NOT_ROUTED,
        parser_profiles.NOT_INSTALLED,
        parser_profiles.REVISION_CHANGED,
        parser_profiles.SOURCE_CHANGED,
        parser_profiles.CODE_CHANGED,
        parser_profiles.HOST_CHANGED,
        parser_profiles.MATCHES,
    ],
)
def test_the_stale_filter_agrees_with_the_profile_codes(code, reviewer, settings, tmp_path):
    install(settings, tmp_path, plugin_source())
    identity = dict(registry.parser_identity(registry.parsers()[0]))
    host = registry.host_implementation_digest()
    routing = {
        "selected_parser": identity,
        "layout_matches": [identity],
        "host_implementation": host,
    }
    layout = {key: identity[key] for key in ("family", "version", "revision")}
    if code == parser_profiles.NOT_RECORDED:
        routing = {}
    elif code == parser_profiles.NOT_ROUTED:
        routing = {"selected_parser": None, "layout_matches": [], "host_implementation": host}
    elif code == parser_profiles.NOT_INSTALLED:
        layout["family"] = "ghost_family"
        routing["selected_parser"] = {**identity, "family": "ghost_family"}
    elif code == parser_profiles.REVISION_CHANGED:
        layout["revision"] = "retired"
    elif code == parser_profiles.SOURCE_CHANGED:
        routing["selected_parser"] = {**identity, "fingerprint": "0" * 64}
    elif code == parser_profiles.CODE_CHANGED:
        routing["selected_parser"] = {**identity, "code_fingerprint": "0" * 64}
    elif code == parser_profiles.HOST_CHANGED:
        routing["host_implementation"] = "0" * 64
    document = recorded_document(routing=routing, name=code, **layout)

    attempt = document.extractions.latest("revision")
    listed = set(
        parser_profiles.stale_documents(Document.objects.all()).values_list("pk", flat=True)
    )

    assert parser_profiles.profile_state(attempt)[0] == code
    assert (document.pk in listed) == (code in presentation.PROFILE_REASONS)
    assert presentation.parser_state(attempt)["stale"] == (code in presentation.PROFILE_REASONS)


def test_bulk_reparse_appends_a_current_attempt_per_document(reviewer, settings, tmp_path, client):
    first = stale_document(client, settings, tmp_path)
    second = another_document(tmp_path)
    before = list(first.extractions.values_list("revision", "candidate"))

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(first.pk), str(second.pk)],
            f"revision_{first.pk}": str(first.extraction_revision),
            f"revision_{second.pk}": str(second.extraction_revision),
        },
        follow=True,
    )
    body = response.content.decode()

    assert response.status_code == 200
    assert "is ready for review" in body
    for document in (first, second):
        document.refresh_from_db()
        attempt = document.extractions.latest("revision")
        assert parser_profiles.profile_state(attempt)[0] == parser_profiles.MATCHES
    assert list(first.extractions.values_list("revision", "candidate"))[: len(before)] == before


def test_bulk_reparse_retains_an_approval(reviewer, settings, tmp_path, client):
    document = stale_document(client, settings, tmp_path)
    invoice = approved(client, document)
    before = (invoice.status, invoice.review_revision)

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(document.pk)],
            f"revision_{document.pk}": str(document.extraction_revision),
        },
        follow=True,
    )

    invoice.refresh_from_db()
    document.refresh_from_db()
    assert response.status_code == 200
    assert (invoice.status, invoice.review_revision) == before
    assert document.extractions.count() == 2


def test_bulk_reparse_skips_a_row_whose_revision_moved(reviewer, settings, tmp_path, client):
    first = stale_document(client, settings, tmp_path)
    second = another_document(tmp_path)

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(first.pk), str(second.pk)],
            f"revision_{first.pk}": str(first.extraction_revision),
            f"revision_{second.pk}": "0",
        },
        follow=True,
    )
    body = response.content.decode()

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.extractions.count() == 2
    assert second.extractions.count() == 1
    assert "a newer extraction exists" in body


def test_bulk_reparse_reports_a_failed_read_as_needing_attention(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    configure_vendor()
    document, _, _ = upload(tmp_path, pages())
    (Path(settings.MEDIA_ROOT) / document.original_path).unlink()

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(document.pk)],
            f"revision_{document.pk}": str(document.extraction_revision),
        },
        follow=True,
    )
    body = response.content.decode()

    attempt = document.extractions.latest("revision")
    assert attempt.error
    assert "needs attention" in body
    assert "is ready for review" not in body


def test_bulk_reparse_reports_a_deleted_row_and_continues(reviewer, settings, tmp_path, client):
    document = stale_document(client, settings, tmp_path)
    gone = Document.objects.order_by("-pk").values_list("pk", flat=True).first() + 1

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(document.pk), str(gone)],
            f"revision_{document.pk}": str(document.extraction_revision),
            f"revision_{gone}": "0",
        },
        follow=True,
    )
    body = response.content.decode()

    assert f"Document {gone}: it is no longer available" in body
    assert document.extractions.count() == 2


def test_bulk_reparse_skips_a_manual_entry(reviewer, client):
    document = Document.objects.create(source=Document.Source.MANUAL, state=Document.State.REVIEW)

    response = client.post(
        reverse("bills:reparse_documents"),
        {"documents": [str(document.pk)], f"revision_{document.pk}": "0"},
        follow=True,
    )

    assert document.extractions.count() == 0
    assert "manual entries have no original PDF" in response.content.decode()


def test_bulk_reparse_refuses_an_id_outside_the_column_range(reviewer, client):
    response = client.post(
        reverse("bills:reparse_documents"),
        {"documents": [str(2**63)], f"revision_{2**63}": "0"},
        follow=True,
    )

    assert response.status_code == 200
    assert "The selection is invalid; reload the documents list." in response.content.decode()


def test_bulk_reparse_refuses_more_than_twenty_five_documents(reviewer, client):
    documents = Document.objects.bulk_create(
        [
            Document(sha256=f"{index:064x}", original_filename=f"many-{index}.pdf")
            for index in range(26)
        ]
    )

    response = client.post(
        reverse("bills:reparse_documents"),
        {
            "documents": [str(document.pk) for document in documents],
            **{f"revision_{document.pk}": "0" for document in documents},
        },
        follow=True,
    )

    assert "at most 25 documents" in response.content.decode()
    assert not any(document.extractions.exists() for document in documents)


def test_bulk_reparse_refuses_a_row_without_its_revision(reviewer, settings, tmp_path, client):
    document = stale_document(client, settings, tmp_path)

    response = client.post(
        reverse("bills:reparse_documents"),
        {"documents": [str(document.pk)]},
        follow=True,
    )

    assert "The selection changed" in response.content.decode()
    assert document.extractions.count() == 1


def test_bulk_reparse_shares_the_single_document_access_policy(settings, tmp_path, client):
    response = client.post(reverse("bills:reparse_documents"), {"documents": ["1"]})
    single = client.post("/documents/1/reparse/", {"extraction_revision": 0})

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login/")
    assert single.status_code == 302
    assert single.headers["Location"].startswith("/login/")


def test_bulk_reparse_is_open_to_the_same_users_as_reparse(
    client, django_user_model, settings, tmp_path
):
    document = stale_document(client, settings, tmp_path)
    single, _, _ = upload(tmp_path, pages(), filename="single.pdf")
    planner = django_user_model.objects.create_user("synthetic-routing-planner")
    client.force_login(planner)

    assert (
        client.post(
            f"/documents/{single.pk}/reparse/",
            {"extraction_revision": single.extraction_revision},
        ).status_code
        == 302
    )
    assert (
        client.post(
            reverse("bills:reparse_documents"),
            {
                "documents": [str(document.pk)],
                f"revision_{document.pk}": str(document.extraction_revision),
            },
        ).status_code
        == 302
    )
    single.refresh_from_db()
    document.refresh_from_db()
    assert single.extractions.count() == 2
    assert document.extractions.count() == 2


def test_the_reparse_form_requires_a_revision_for_each_row(reviewer):
    document = Document.objects.create(sha256="4" * 64, original_filename="no-revision.pdf")
    form = BulkReparseForm(QueryDict(f"documents={document.pk}"))

    assert not form.is_valid()
    assert "The selection changed" in form.errors["__all__"][0]


def test_parsers_page_names_the_tracked_example_directory(reviewer, settings, client):
    settings.HOUSE_BILLS_PARSER_PLUGINS = str(EXAMPLES)
    registry.reset()

    response = client.get("/parsers/")
    body = response.content.decode()

    assert "tracked-example" in body
    assert str(EXAMPLES) not in body
    assert registry.status().directory not in body
    assert "ends up in the repository and in CI" in body


def test_parsers_page_names_an_operator_directory_without_its_path(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())

    body = client.get("/parsers/").content.decode()

    assert "operator directory" in body
    assert str(tmp_path) not in body
    assert registry.status().directory not in body


def test_parsers_page_reports_an_unconfigured_directory(reviewer, settings, client):
    settings.HOUSE_BILLS_PARSER_PLUGINS = ""
    registry.reset()

    body = client.get("/parsers/").content.decode()

    assert "unconfigured" in body


def test_parsers_page_states_the_gate_without_resetting_the_registry(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    discovery = registry.status()

    body = client.get("/parsers/").content.decode()

    assert "The deployment gate passes for this worker" in body
    assert registry.status() is discovery
    assert "<dt>Plugin set</dt>" in body
    assert registry.parser_set_digest(settings.APP_VERSION)[:8] in body


def test_parsers_page_reports_the_gate_failures(reviewer, settings, tmp_path, client):
    directory = install(settings, tmp_path, plugin_source())
    (directory / "broken.py").write_text(plugin_source(family="Bad"), encoding="utf-8")
    registry.reset()
    vendor, _ = configure_vendor()
    VendorLayoutFamily.objects.bulk_create(
        [VendorLayoutFamily(vendor=vendor, family="plugin_unavailable")]
    )

    body = client.get("/parsers/").content.decode()

    assert "The deployment gate would fail for this worker" in body
    assert "<li>The parser directory reported load errors.</li>" in body
    assert (
        "<li>A configured vendor references an invoice format with no installed parser "
        "(plugin_unavailable).</li>" in body
    )


def test_the_documents_list_offers_the_stale_filter_as_a_link(reviewer, client):
    body = client.get("/documents/").content.decode()

    assert f'href="/documents/?parser={parser_profiles.STALE}"' in body
    assert (
        f'href="/documents/?parser={parser_profiles.STALE}"'
        not in client.get(f"/documents/?parser={parser_profiles.STALE}").content.decode()
    )
    assert (
        'href="/documents/?processing="'
        in client.get(f"/documents/?parser={parser_profiles.STALE}").content.decode()
    )


def test_a_stale_vendor_format_row_is_linked_from_the_parsers_page(
    reviewer, settings, tmp_path, client
):
    install(settings, tmp_path, plugin_source())
    vendor, _ = configure_vendor()
    VendorLayoutFamily.objects.bulk_create(
        [VendorLayoutFamily(vendor=vendor, family="plugin_unavailable")]
    )

    body = client.get("/parsers/").content.decode()

    assert reverse("admin:bills_vendor_change", args=[vendor.pk]) in body
