"""Prepare a fresh, explicitly disposable browser-check installation and invented PDFs."""

import os
from pathlib import Path

import django

from tests.current_formats import chart_supply, cover_supply, monthly_network, quarterly_waste
from tests.synthetic import multi_service, shared_supply, write_pdf


def prepare_stale_document(path):
    """A document whose latest attempt a parser change really invalidated.

    A browser session cannot install a parser file, so the harness records the attempt
    the way the previous revision would have: the same parser, a retired revision. The
    documents list, the stale filter and bulk re-parse then have a row to act on, and a
    re-parse is what clears it.
    """
    from bills import storage
    from bills.services import record_extraction

    with path.open("rb") as handle:
        document, _ = storage.ingest_pdf(handle, filename="stale.pdf")
    attempt = document.extractions.latest("revision")
    routing = attempt.candidate["routing"]
    retired = {**routing["selected_parser"], "revision": "retired"}
    record_extraction(
        document.pk,
        layout_family=attempt.layout_family,
        layout_version=attempt.layout_version,
        parser_revision="retired",
        routing={**routing, "selected_parser": retired, "layout_matches": [retired]},
        needs_review=True,
    )


def main():
    if os.environ.get("HOUSE_BILLS_BROWSER_CHECK") != "true":
        raise RuntimeError("Use HOUSE_BILLS_BROWSER_CHECK=true on isolated browser-check storage.")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "house_bills.settings.development")
    django.setup()
    from django.contrib.auth import get_user_model

    from bills.models import Document, Property, Vendor

    if any(model.objects.exists() for model in (get_user_model(), Document, Property, Vendor)):
        raise RuntimeError(
            "Browser checks require a fresh installation; existing records are retained."
        )
    get_user_model().objects.create_superuser(
        "synthetic-browser-reviewer", password="synthetic-browser-password"
    )
    get_user_model().objects.create_user(
        "synthetic-browser-viewer", password="synthetic-browser-password"
    )
    fixtures = (
        Path(os.environ.get("HOUSE_BILLS_BROWSER_ARTIFACT_DIR", ".playwright-cli")) / "fixtures"
    )
    fixtures.mkdir(parents=True, exist_ok=True)
    pages = shared_supply()
    pages[0].append("VAT-nr SE000000999901")
    write_pdf(fixtures / "shared.pdf", pages)
    write_pdf(fixtures / "unsupported.pdf", [["Wholly synthetic unsupported water credit"]])
    warning_pages = [
        [
            line
            for line in page
            if not (isinstance(line, str) and line.startswith("Avläsning") and "kWh" in line)
        ]
        for page in multi_service()
    ]
    warning_pages[0].append("VAT-nr SE000000999901")
    write_pdf(fixtures / "section-warning.pdf", warning_pages)
    reading_pages = [
        [line.replace("880001", "880005") if isinstance(line, str) else line for line in page]
        for page in multi_service(split_network_readings=True)
    ]
    reading_pages[0].append("VAT-nr SE000000999901")
    write_pdf(fixtures / "multiple-readings.pdf", reading_pages)
    for filename, factory in (
        ("quarterly-waste.pdf", quarterly_waste),
        ("cover-supply.pdf", cover_supply),
        ("chart-supply.pdf", chart_supply),
        ("monthly-network.pdf", monthly_network),
    ):
        pages = factory()
        pages[0].append("VAT-nr SE000000999901")
        write_pdf(fixtures / filename, pages)
    stale_pages = [
        [line.replace("880003", "880004") if isinstance(line, str) else line for line in page]
        for page in shared_supply()
    ]
    stale_pages[0].append("VAT-nr SE000000999901")
    write_pdf(fixtures / "stale.pdf", stale_pages)
    prepare_stale_document(fixtures / "stale.pdf")
    print("Fresh browser-check user and synthetic PDFs prepared.")


if __name__ == "__main__":
    main()
