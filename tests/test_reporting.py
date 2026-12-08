"""Approved reporting semantics through ordinary, read-only SQLite queries."""

import copy
import hashlib
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from bills.analytics_reporting import comparison_value, read_unit_costs
from bills.models import (
    BillingSection,
    Document,
    Invoice,
    Property,
    PropertyService,
    ServiceInvoiceException,
    ServiceVendorAssignment,
    Subcategory,
    Usage,
    Vendor,
    VendorBillingSchedule,
    VendorIssuerIdentifier,
    VendorLayoutFamily,
)
from bills.parsing.reader import read_pdf
from bills.parsing.types import Candidate, Evidence, Section
from bills.parsing.types import Usage as ProposedUsage
from bills.reporting import read_consumption_page, read_report, report_filters, reporting_reader
from bills.reporting_data import SELECTION_CACHE, ReportingSnapshot, surviving_intervals
from bills.services import approve_review, record_extraction
from bills.storage import ingest_pdf
from bills.views import _previous_month
from bills.waste_reporting import ReportTooBroad
from tests.api.helpers import editable_allocations
from tests.examples import layout_02

from .synthetic import shared_supply, write_pdf

pytestmark = pytest.mark.django_db(transaction=True)

START, END = date(2024, 2, 1), date(2024, 3, 1)
EVIDENCE = Evidence(1, "Wholly synthetic reporting evidence", (0, 0, 100, 20))


def usage(
    quantity=100_125,
    *,
    start=START,
    end=END,
    basis="measured",
    utility="electricity",
    subcategory="",
):
    return ProposedUsage(
        utility=utility,
        unit={"electricity": "kWh", "water": "m3", "waste": "kg"}[utility],
        quantity_milli=quantity,
        start=start,
        end=end,
        basis=basis,
        evidence=EVIDENCE,
        subcategory=subcategory,
    )


def allocation(
    house,
    *,
    service="electricity_network",
    subcategory="",
    usages=(),
    net=10_000,
    start=START,
    end=END,
):
    return {
        "house": house,
        "service": service,
        "subcategory": subcategory,
        "usages": usages,
        "net": net,
        "start": start,
        "end": end,
    }


def demand_allocation(house, quantity, *, start=START, end=END, net=10_000):
    return allocation(
        house,
        service="electricity",
        subcategory="electricity_demand",
        usages=[
            replace(
                usage(
                    quantity,
                    start=start,
                    end=end,
                    basis="billed",
                    subcategory="electricity_demand",
                ),
                unit="kW",
            )
        ],
        start=start,
        end=end,
        net=net,
    )


@pytest.fixture
def ledger(tmp_path, settings, django_user_model):
    settings.MEDIA_ROOT = tmp_path / "originals"
    actor = django_user_model.objects.create_user("synthetic-report-reviewer")
    houses = [
        Property.objects.create(name=f"Synthetic House {i}", slug=f"house-{i}") for i in (1, 2)
    ]
    vendor = Vendor.objects.create(name="Synthetic Utilities", slug="synthetic-utilities")
    candidates, assignments = {}, {}

    def make(
        specifications,
        *,
        invoice_date=date(2024, 3, 5),
        rounding=0,
        kind="invoice",
        issuer=None,
        source=Document.Source.UPLOAD,
    ):
        number = Document.objects.count() + 1
        document = Document.objects.create(
            source=source,
            sha256=(
                hashlib.sha256(f"wholly-synthetic-report-{number}".encode()).hexdigest()
                if source == Document.Source.UPLOAD
                else ""
            ),
            original_filename=f"synthetic-{number}.pdf" if source == Document.Source.UPLOAD else "",
        )
        invoice = Invoice.objects.create(document=document)
        sections = [
            Section(
                section_id=f"section-{position}",
                service=spec["service"],
                subcategory=spec["subcategory"],
                identifiers=[],
                usages=list(spec["usages"]),
                start=spec["start"],
                end=spec["end"],
                net_minor=spec["net"],
                vat_minor=spec["net"] // 4,
                gross_minor=spec["net"] + spec["net"] // 4,
                period_evidence=EVIDENCE,
                tax_evidence=EVIDENCE,
                total_evidence=EVIDENCE,
            )
            for position, spec in enumerate(specifications)
        ]
        net = sum(section.net_minor for section in sections)
        vat = sum(section.vat_minor for section in sections)
        candidate = Candidate(
            layout_family="layout_01",
            layout_version="v1",
            parser_revision="synthetic-report",
            reference=f"SYNTHETIC-REPORT-{number}",
            invoice_date=invoice_date,
            due_date=None,
            currency="SEK",
            net_minor=net,
            vat_minor=vat,
            rounding_minor=rounding,
            invoice_total_minor=net + vat + rounding,
            amount_due_minor=net + vat + rounding,
            header_evidence={},
            sections=sections,
        )
        properties = {
            section.section_id: spec["house"]
            for section, spec in zip(sections, specifications, strict=True)
        }
        candidates[invoice.pk], assignments[invoice.pk] = candidate, properties
        return approve_review(
            invoice.pk,
            expected_revision=0,
            candidate=candidate,
            vendor=issuer or vendor,
            section_properties=properties,
            actor=actor,
            kind=kind,
        )

    def correct(invoice, candidate):
        return approve_review(
            invoice.pk,
            expected_revision=invoice.review_revision,
            candidate=candidate,
            vendor=invoice.vendor,
            section_properties=assignments[invoice.pk],
            actor=actor,
            kind=invoice.kind,
        )

    return {
        "make": make,
        "correct": correct,
        "houses": houses,
        "vendor": vendor,
        "actor": actor,
        "candidates": candidates,
    }


def rows(view):
    with reporting_reader() as reader:
        return [dict(row) for row in reader.execute(f"SELECT * FROM {view}")]


def test_report_labels_stay_in_snapshot_without_orm_queries(ledger, monkeypatch):
    import bills.reporting as reporting

    ledger["make"](
        [allocation(ledger["houses"][0], usages=[usage(subcategory="electricity_network")])]
    )
    Subcategory.objects.filter(pk="electricity_network").update(
        name="Snapshot network", is_active=False
    )

    @contextmanager
    def concurrent_reader():
        with reporting_reader() as reader:
            yield reader
            Subcategory.objects.filter(pk="electricity_network").update(name="Later network")

    original_label = reporting.subcategory_label
    lookups = []

    def snapshot_label(*args, catalogue=None):
        assert catalogue is not None
        lookups.append(args)
        return original_label(*args, catalogue=catalogue)

    monkeypatch.setattr(reporting, "reporting_reader", concurrent_reader)
    monkeypatch.setattr(reporting, "subcategory_label", snapshot_label)
    with CaptureQueriesContext(connection) as queries:
        result = read_report()
    assert [query["sql"].split()[0] for query in queries] == ["UPDATE"]
    assert lookups
    assert result["costs"][0]["subcategory_label"] == "Snapshot network"
    assert result["breakdown"][0]["subcategory_label"] == "Snapshot network"
    assert Subcategory.objects.get(pk="electricity_network").name == "Later network"


@pytest.mark.parametrize(
    ("service", "utility"), [("electricity_network", "electricity"), ("water", "water")]
)
def test_manual_consumption_sources_follow_billed_dates(ledger, client, service, utility):
    house = ledger["houses"][0]
    invoice = ledger["make"](
        [allocation(house, service=service, usages=[usage(utility=utility)])],
        source=Document.Source.MANUAL,
    )
    filters = {"property_id": house.pk, "date_from": START, "date_to": date(2024, 2, 29)}
    report = read_report(**filters)
    assert report["costs"] == []
    assert report["consumption"][0]["quantity_milli"] == 100_125
    assert report["manual_invoices"] == 1
    assert report["total_invoices"] == 1 and report["pdf_invoices"] == 0
    assert report["manual_document_ids"] == [invoice.document_id]
    assert read_report()["manual_invoices"] == 1
    assert read_report(**{**filters, "property_id": ledger["houses"][1].pk})["manual_invoices"] == 0
    assert read_report(date_to=date(2024, 1, 31))["manual_document_ids"] == []

    client.force_login(ledger["actor"])
    page = client.get(
        reverse("bills:reports"),
        {"property": house.pk, "date_from": "2024-02-01", "date_to": "2024-03-31"},
    )
    assert page.status_code == 200
    assert b'class="report-total"' in page.content


def test_filtered_consumption_issues_hide_only_manual_pdf_links(ledger, client):
    specifications = [allocation(ledger["houses"][0], usages=[usage()])]
    manual_invoices = [
        ledger["make"](specifications, source=Document.Source.MANUAL) for _ in range(2)
    ]
    uploaded_invoice = ledger["make"](specifications)
    report = read_report(date_from=START, date_to=date(2024, 2, 29))
    assert report["costs"] == report["consumption"] == []
    assert len(report["issues"]) == 3
    assert report["manual_invoices"] == 2
    assert report["total_invoices"] == 3 and report["pdf_invoices"] == 1
    assert report["manual_document_ids"] == [invoice.document_id for invoice in manual_invoices]

    client.force_login(ledger["actor"])
    page = client.get(
        reverse("bills:reports_consumption"),
        {"date_from": "2024-02-01", "date_to": "2024-02-29"},
    )
    assert page.status_code == 200
    html = page.content.decode()
    for invoice in manual_invoices:
        assert reverse("bills:review", args=[invoice.document_id]) in html
        assert reverse("bills:source_view", args=[invoice.document_id]) not in html
    assert reverse("bills:source_view", args=[uploaded_invoice.document_id]) in html


def test_review_records_and_private_proposals_are_absent_from_all_reporting_views(ledger):
    draft = Invoice.objects.create(
        document=Document.objects.create(sha256="a" * 64, original_filename="synthetic-draft.pdf")
    )
    section = BillingSection.objects.create(
        invoice=draft,
        section_id="draft",
        property=ledger["houses"][0],
        service="electricity_network",
        net_minor=100,
        vat_minor=25,
        gross_minor=125,
        start=START,
        end=END,
    )
    Usage.objects.create(
        section=section,
        position=0,
        utility="electricity",
        unit="kWh",
        quantity_milli=1000,
        start=START,
        end=END,
        basis="measured",
        evidence={"page": 1, "text": "Private synthetic candidate", "bbox": [0, 0, 1, 1]},
    )
    record_extraction(draft.document_id, error="Synthetic unsupported PDF")
    for view in (
        "reporting_invoices",
        "reporting_costs",
        "reporting_usage",
        "reporting_electricity_selection",
        "reporting_electricity_usage",
    ):
        assert rows(view) == []
    assert read_report() == {
        "waste_total": {"currency": "SEK", "net_minor": 0, "vat_minor": 0, "gross_minor": 0},
        "waste_totals_by_property": [],
        "waste_fractions": [],
        "waste_general": [],
        "waste_other_services": [],
        "waste_details": [],
        "waste_detail_count": 0,
        "costs": [],
        "consumption": [],
        "breakdown": [],
        "issues": [],
        "billed_power": [],
        "billed_power_summary": [],
        "total_invoices": 0,
        "pdf_invoices": 0,
        "manual_invoices": 0,
        "manual_document_ids": [],
    }


def test_billed_power_summary_averages_by_property_and_filters_whole_billed_periods(ledger, client):
    first, second = ledger["houses"]
    january, march, april, may = (date(2024, month, 1) for month in (1, 3, 4, 5))
    invoice = ledger["make"](
        [
            demand_allocation(first, 1000, start=january, end=START),
            demand_allocation(first, 3138),
            demand_allocation(first, 3999, start=march, end=april),
            demand_allocation(first, 99_000, start=april, end=may),
            demand_allocation(second, 9000),
        ],
        source=Document.Source.MANUAL,
    )
    report = read_report(date_from=january, date_to=date(2024, 3, 31))
    assert len(report["billed_power"]) == 4
    summary, other = report["billed_power_summary"]
    assert (summary["property_id"], summary["value_count"], summary["average_milli"]) == (
        first.pk,
        3,
        2712,
    )
    assert (summary["highest"]["quantity_milli"], summary["highest"]["period_start"]) == (
        3999,
        march,
    )
    assert (summary["lowest"]["quantity_milli"], summary["lowest"]["period_start"]) == (
        1000,
        january,
    )
    assert (other["property_id"], other["average_milli"]) == (second.pk, 9000)
    assert report["consumption"] == report["issues"] == []
    selected = read_report(
        property_id=first.pk, date_from=date(2024, 3, 15), date_to=date(2024, 3, 15)
    )
    assert len(selected["billed_power_summary"]) == 1
    assert selected["billed_power_summary"][0]["average_milli"] == 3999
    assert selected["billed_power_summary"][0]["value_count"] == 1
    client.force_login(ledger["actor"])
    response = client.get(
        reverse("bills:reports_consumption"), {"date_from": "2024-01-01", "date_to": "2024-03-31"}
    )
    assert response.status_code == 200
    assert b"2,712 kW" in response.content
    assert b"March 2024" in response.content and b"January 2024" in response.content
    assert b'<details id="billed-power-details">' in response.content
    assert b"Billed power invoice details" in response.content
    assert reverse("bills:invoice", args=[invoice.pk]).encode() in response.content


def test_billed_power_average_includes_explicit_zero_and_rounds_without_filling_missing_months(
    ledger,
):
    house = ledger["houses"][0]
    ledger["make"](
        [
            demand_allocation(house, 0, start=date(2024, 1, 1), end=START),
            demand_allocation(house, 1, start=END, end=date(2024, 4, 1)),
        ]
    )
    summary = read_report()["billed_power_summary"][0]
    assert (summary["value_count"], summary["average_milli"]) == (2, 1)
    assert summary["lowest"]["quantity_milli"] == 0
    empty = read_report(date_from=START, date_to=date(2024, 2, 29))
    assert empty["billed_power_summary"] == empty["billed_power"] == []


def test_billed_power_extrema_keep_latest_tied_month_and_exact_nonmonthly_periods(ledger, client):
    first, second = ledger["houses"]
    split = date(2024, 2, 15)
    ledger["make"](
        [
            demand_allocation(first, 5000, start=date(2024, 1, 1), end=START),
            demand_allocation(first, 2000),
            demand_allocation(first, 5000, start=END, end=date(2024, 4, 1)),
            demand_allocation(second, 2000, end=split),
            demand_allocation(second, 4000, start=split, end=date(2024, 4, 1)),
        ]
    )
    summary, partial = read_report()["billed_power_summary"]
    assert summary["average_milli"] == 4000
    assert summary["highest"]["period_start"] == END and summary["highest_other_count"] == 1
    assert summary["highest"]["is_calendar_month"]
    assert summary["lowest"]["period_start"] == START and summary["lowest_other_count"] == 0
    assert partial["average_milli"] == 3000
    assert (
        not partial["highest"]["is_calendar_month"] and not partial["lowest"]["is_calendar_month"]
    )
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_consumption"))
    assert b"and 1 other period" in response.content
    assert "2024-02-15 – 2024-03-31".encode() in response.content
    assert "2024-02-01 – 2024-02-14".encode() in response.content


def test_billed_power_credit_cancels_one_older_matching_value_and_keeps_replacement(ledger):
    house = ledger["houses"][0]
    original = ledger["make"]([demand_allocation(house, 3000)])
    duplicate = ledger["make"]([demand_allocation(house, 3000)])
    ledger["make"]([demand_allocation(house, -3000, net=-10_000)], kind="credit")
    replacement = ledger["make"]([demand_allocation(house, 4000)])
    report = read_report()
    summary = report["billed_power_summary"][0]
    assert summary["average_milli"] == 3500 and summary["value_count"] == 2
    assert summary["highest"]["invoice_id"] == replacement.pk
    assert summary["lowest"]["invoice_id"] == duplicate.pk
    assert summary["lowest"]["invoice_id"] != original.pk
    assert summary["unmatched_credit_count"] == 0
    assert len(report["billed_power"]) == 4
    # Removing the uncancelled duplicate leaves the replacement as the only value.
    ledger["make"]([demand_allocation(house, -3000, net=-10_000)], kind="credit")
    summary = read_report()["billed_power_summary"][0]
    assert summary["average_milli"] == 4000 and summary["value_count"] == 1


@pytest.mark.parametrize("mismatch", ["vendor", "property", "period", "quantity"])
def test_unmatched_power_credits_remain_in_details_without_distorting_statistics(ledger, mismatch):
    first, second = ledger["houses"]
    ledger["make"]([demand_allocation(first, 3000)])
    credit = demand_allocation(second if mismatch == "property" else first, -3000, net=-10_000)
    kwargs = {"kind": "credit"}
    if mismatch == "vendor":
        kwargs["issuer"] = Vendor.objects.create(name="Other Synthetic Vendor", slug="other-vendor")
    elif mismatch == "period":
        credit = demand_allocation(first, -3000, start=date(2024, 1, 1), end=START, net=-10_000)
    elif mismatch == "quantity":
        credit = demand_allocation(first, -2000, net=-10_000)
    ledger["make"]([credit], **kwargs)
    report = read_report()
    assert len(report["billed_power"]) == 2
    first_summary = report["billed_power_summary"][0]
    assert first_summary["average_milli"] == 3000 and first_summary["value_count"] == 1
    assert sum(row["unmatched_credit_count"] for row in report["billed_power_summary"]) == 1
    if mismatch == "property":
        second_summary = report["billed_power_summary"][1]
        assert second_summary["average_milli"] is None and second_summary["value_count"] == 0
        assert second_summary["highest"] is second_summary["lowest"] is None


def test_costs_and_usage_have_independent_grains_exact_values_and_native_timestamps(ledger):
    house = ledger["houses"][0]
    split = date(2024, 2, 15)
    invoice = ledger["make"](
        [
            allocation(house, usages=[usage(25_125, end=split), usage(75_000, start=split)]),
            allocation(
                house, service="water", usages=[usage(-1500, utility="water", basis="reversal")]
            ),
            allocation(house, service="other", net=2000),
        ],
        rounding=42,
    )
    costs, billed = rows("reporting_costs"), rows("reporting_usage")
    assert len(costs) == 3 and len(billed) == 3
    assert sum(row["gross_minor"] for row in costs) == 27_500
    header = rows("reporting_invoices")[0]
    assert header["invoice_total_minor"] == 27_542 and header["rounding_minor"] == 42
    assert header["amount_due_minor"] == invoice.amount_due_minor
    assert all("rounding_minor" not in row and "invoice_total_minor" not in row for row in costs)
    assert costs[0]["invoice_time"] == int(datetime(2024, 3, 5, tzinfo=UTC).timestamp())
    assert costs[0]["period_start_time"] == int(datetime(2024, 2, 1, tzinfo=UTC).timestamp())
    assert costs[0]["period_end"] == "2024-03-01"
    assert all(type(row["approved_time"]) is int for row in costs)
    assert {(row["period_start"], row["period_end"]) for row in billed} == {
        ("2024-02-01", "2024-02-15"),
        ("2024-02-15", "2024-03-01"),
        ("2024-02-01", "2024-03-01"),
    }
    assert next(row for row in billed if row["utility"] == "water")["quantity_milli"] == -1500
    assert all(row["source_page"] == 1 for row in billed)
    assert not {"identifiers", "evidence", "original_path", "approved_by_id"} & billed[0].keys()
    report = read_report()
    assert sum(row["gross_minor"] for row in report["costs"]) == 27_500
    assert {(row["utility"], row["quantity_milli"]) for row in report["consumption"]} == {
        ("electricity", 100_125),
        ("water", -1500),
    }


def test_shared_invoice_stays_one_header_with_distinct_property_service_costs(ledger):
    first, second = ledger["houses"]
    ledger["make"](
        [
            allocation(first, usages=[usage()]),
            allocation(
                first,
                service="electricity_supply",
                net=8000,
                usages=[usage(100_125, basis="billed")],
            ),
            allocation(
                second,
                service="electricity_supply",
                net=4000,
                usages=[usage(50_000, basis="billed")],
            ),
        ],
        rounding=-1,
    )
    with reporting_reader() as reader:
        totals = reader.execute(
            """
            SELECT property_id, sum(gross_minor) FROM reporting_costs
            WHERE service IN ('electricity_network', 'electricity_supply')
            GROUP BY property_id ORDER BY property_id
            """
        ).fetchall()
        assert [tuple(row) for row in totals] == [(first.pk, 22_500), (second.pk, 5000)]
        assert reader.execute("SELECT count(*) FROM reporting_invoices").fetchone()[0] == 1
    assert len(rows("reporting_usage")) == 3
    selected = rows("reporting_electricity_usage")
    assert {
        (row["property_id"], row["source_selection"], row["quantity_milli"]) for row in selected
    } == {(first.pk, "network", 100_125), (second.pk, "supply_fallback", 50_000)}


def test_network_preference_handles_multiple_readings_and_later_invoice_dates(ledger):
    house = ledger["houses"][0]
    split = date(2024, 2, 15)
    ledger["make"](
        [allocation(house, service="electricity_supply", usages=[usage(99_000, basis="billed")])]
    )
    ledger["make"](
        [allocation(house, usages=[usage(25_125, end=split), usage(75_000, start=split)])],
        invoice_date=date(2024, 4, 5),
    )
    selected = rows("reporting_electricity_selection")
    assert [
        row["source_selection"] for row in selected if row["source_service"] == "electricity_supply"
    ] == ["network_preferred"]
    assert sum(row["quantity_milli"] for row in rows("reporting_electricity_usage")) == 100_125
    report = read_report(date_from=date(2024, 2, 10), date_to=date(2024, 2, 20))
    assert report["costs"] == [] and report["consumption"][0]["quantity_milli"] == 100_125
    assert report["issues"] == []


@pytest.mark.parametrize(
    "network_periods",
    [
        [(date(2024, 2, 10), END)],
        [(START, date(2024, 2, 20))],
        [(START, date(2024, 2, 10)), (date(2024, 2, 15), END)],
    ],
)
def test_partial_coverage_and_internal_gaps_exclude_supply_without_proration(
    ledger, network_periods
):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service="electricity_supply", usages=[usage()])])
    ledger["make"](
        [
            allocation(
                house,
                usages=[usage(20_000, start=start, end=end) for start, end in network_periods],
            )
        ]
    )
    report = read_report()
    assert len(report["issues"]) == 1
    assert report["issues"][0]["selection_reason"] == "partial_network_coverage"
    assert report["consumption"][0]["quantity_milli"] == 20_000 * len(network_periods)
    assert all(
        row["source_service"] == "electricity_network"
        for row in rows("reporting_electricity_usage")
    )


def test_covering_network_period_suppresses_supply_and_adjacent_supply_is_fallback(ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, usages=[usage(200_000, start=date(2024, 1, 1))])])
    ledger["make"]([allocation(house, service="electricity_supply", usages=[usage(100_000)])])
    ledger["make"](
        [
            allocation(
                house,
                service="electricity_supply",
                start=END,
                end=date(2024, 4, 1),
                usages=[usage(150_000, start=END, end=date(2024, 4, 1))],
            )
        ]
    )
    assert {
        (row["source_selection"], row["quantity_milli"])
        for row in rows("reporting_electricity_usage")
    } == {("network", 200_000), ("supply_fallback", 150_000)}
    assert read_report()["issues"] == []


@pytest.mark.parametrize("service", ["electricity_network", "electricity_supply"])
def test_uncancelled_same_source_overlap_is_visible_and_never_summed(ledger, service):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service=service, usages=[usage(basis="estimated")])])
    duplicate = ledger["make"]([allocation(house, service=service, usages=[usage(110_000)])])
    if service == "electricity_network":
        ledger["make"]([allocation(house, service="electricity_supply", usages=[usage(100_000)])])
    report = read_report()
    assert report["consumption"] == []
    assert {row["selection_reason"] for row in report["issues"]} == (
        {"same_source_overlap", "network_source_overlap"}
        if service == "electricity_network"
        else {"same_source_overlap"}
    )
    candidate = copy.deepcopy(ledger["candidates"][duplicate.pk])
    candidate.sections[0].usages[0] = replace(
        candidate.sections[0].usages[0], start=END, end=date(2024, 4, 1)
    )
    ledger["correct"](duplicate, candidate)
    assert read_report()["issues"] == []
    assert len(rows("reporting_electricity_usage")) == 2


@pytest.mark.parametrize("service", ["electricity_network", "electricity_supply"])
def test_full_signed_reversal_and_replacement_keep_all_rows_and_one_net_quantity(ledger, service):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service=service, usages=[usage(100_000, basis="estimated")])])
    ledger["make"](
        [
            allocation(
                house,
                service=service,
                net=-10_000,
                usages=[usage(-100_000, basis="reversal"), usage(110_125)],
            )
        ],
        kind="credit",
    )
    selected = rows("reporting_electricity_usage")
    assert len(selected) == 3
    assert sorted(row["quantity_milli"] for row in selected) == [-100_000, 100_000, 110_125]
    assert read_report()["consumption"][0]["quantity_milli"] == 110_125
    assert read_report()["issues"] == []
    assert sum(row["gross_minor"] for row in rows("reporting_costs")) == 0


def test_one_reversal_cannot_cancel_multiple_positive_records(ledger):
    house = ledger["houses"][0]
    for _ in range(3):
        ledger["make"]([allocation(house, usages=[usage(100_000)])])
    ledger["make"](
        [allocation(house, net=-1000, usages=[usage(-100_000, basis="reversal")])], kind="credit"
    )
    assert read_report()["consumption"] == []
    assert len(read_report()["issues"]) == 4


def test_reversal_from_another_vendor_does_not_resolve_ambiguous_positive_records(ledger):
    house = ledger["houses"][0]
    other = Vendor.objects.create(name="Another Synthetic Vendor", slug="another-vendor")
    for quantity in (100_000, 110_000):
        ledger["make"]([allocation(house, usages=[usage(quantity)])])
    ledger["make"](
        [allocation(house, net=-1000, usages=[usage(-100_000, basis="reversal")])],
        kind="credit",
        issuer=other,
    )
    assert read_report()["consumption"] == []
    assert len(read_report()["issues"]) == 3


def test_standalone_signed_credits_and_different_utilities_keep_units_and_bases(ledger):
    house = ledger["houses"][0]
    ledger["make"](
        [
            allocation(house, net=-1000, usages=[usage(-5000, basis="reversal")]),
            allocation(
                house, service="water", usages=[usage(12_500, utility="water", basis="billed")]
            ),
            allocation(
                house,
                service="waste",
                usages=[usage(19_500, utility="waste", basis="billed_weight")],
            ),
        ],
        kind="credit",
    )
    report = read_report()
    assert {
        (row["utility"], row["unit"], row["quantity_milli"]) for row in report["consumption"]
    } == {("electricity", "kWh", -5000), ("water", "m3", 12_500), ("waste", "kg", 19_500)}
    assert {row["basis"] for row in report["breakdown"]} == {"reversal", "billed", "billed_weight"}


def test_waste_subcategories_keep_separate_signed_totals_and_electricity_categories(client, ledger):
    house = ledger["houses"][0]
    ledger["make"](
        [
            allocation(house, usages=[usage(100_125)]),
            allocation(house, service="electricity_supply", usages=[usage(99_000, basis="billed")]),
            allocation(
                house,
                service="waste",
                usages=[
                    usage(7500, utility="waste", basis="billed_weight", subcategory="restavfall"),
                    usage(12000, utility="waste", basis="billed_weight", subcategory="matavfall"),
                    usage(-2000, utility="waste", basis="reversal", subcategory="matavfall"),
                    usage(1500, utility="waste", basis="billed_weight"),
                ],
            ),
        ]
    )
    report = read_report()
    assert {
        (row["subcategory"], row["quantity_milli"])
        for row in report["consumption"]
        if row["utility"] == "waste"
    } == {
        ("restavfall", 7500),
        ("matavfall", 10000),
        ("", 1500),
    }
    electricity = [row for row in report["consumption"] if row["utility"] == "electricity"]
    assert len(electricity) == 1 and electricity[0]["quantity_milli"] == 100_125
    assert {
        (row["category"], row["subcategory"], row["subcategory_label"]) for row in report["costs"]
    } == {
        ("electricity", "electricity_network", "Electricity network (Elnät)"),
        ("electricity", "electricity_supply", "Electricity supply (Elhandel)"),
        ("waste", "", ""),
    }
    assert {
        (row["subcategory"], row["basis"], row["quantity_milli"])
        for row in report["breakdown"]
        if row["utility"] == "waste"
    } == {
        ("restavfall", "billed_weight", 7500),
        ("matavfall", "billed_weight", 12000),
        ("matavfall", "reversal", -2000),
        ("", "billed_weight", 1500),
    }
    assert {row["subcategory"] for row in rows("reporting_usage")} == {
        "electricity_network",
        "electricity_supply",
        "restavfall",
        "matavfall",
        "",
    }
    client.force_login(ledger["actor"])
    consumption_body = client.get(reverse("bills:reports_consumption")).content.decode()
    costs_body = client.get(reverse("bills:reports_costs")).content.decode()
    assert all(label in consumption_body for label in ("Restavfall", "Matavfall"))
    assert "Electricity" in costs_body and "report-bars" in costs_body


@pytest.mark.parametrize("sign", [1, -1])
def test_reports_round_sums_and_count_sources_without_changing_invoice_precision(
    client, ledger, sign
):
    house = ledger["houses"][0]
    specifications = [
        allocation(
            house,
            service="water",
            net=sign * 20,
            usages=[usage(sign * 300, utility="water", basis="billed" if sign > 0 else "reversal")],
        )
    ]
    invoice = ledger["make"](specifications, kind="invoice" if sign > 0 else "credit")
    ledger["make"](
        specifications,
        source=Document.Source.MANUAL,
        kind="invoice" if sign > 0 else "credit",
    )
    report = read_report()
    assert report["costs"][0]["gross_minor"] == sign * 50
    assert report["consumption"][0]["quantity_milli"] == sign * 600
    assert (report["total_invoices"], report["pdf_invoices"], report["manual_invoices"]) == (
        2,
        1,
        1,
    )
    client.force_login(ledger["actor"])
    costs_body = client.get(reverse("bills:reports_costs")).content.decode()
    consumption_body = client.get(reverse("bills:reports_consumption")).content.decode()
    overview_body = client.get(reverse("bills:reports")).content.decode()
    assert f"{sign} SEK" in costs_body
    assert f"{sign} m³" in consumption_body
    assert 'class="report-total"' in overview_body
    detail = client.get(reverse("bills:invoice", args=[invoice.pk])).content.decode()
    prefix = "-" if sign < 0 else ""
    assert f"{prefix}0,25 SEK" in detail and f"{prefix}0,300 m³" in detail
    invoice.refresh_from_db()
    assert invoice.invoice_total_minor == sign * 25


def test_approval_correction_and_failed_save_refresh_without_repeating_history(ledger):
    invoice = ledger["make"]([allocation(ledger["houses"][0], usages=[usage()])])
    old_usage_id = rows("reporting_usage")[0]["usage_id"]
    candidate = copy.deepcopy(ledger["candidates"][invoice.pk])
    candidate.sections[0].usages[0] = replace(
        candidate.sections[0].usages[0], quantity_milli=111_125
    )
    candidate.sections[0].net_minor += 100
    candidate.sections[0].gross_minor += 100
    candidate.net_minor += 100
    candidate.invoice_total_minor += 100
    candidate.amount_due_minor += 100
    approved = ledger["correct"](invoice, candidate)
    assert approved.review_revision == 2 and approved.reviews.count() == 2
    assert rows("reporting_usage")[0]["usage_id"] != old_usage_id
    assert read_report()["consumption"][0]["quantity_milli"] == 111_125
    assert read_report()["costs"][0]["gross_minor"] == 12_600
    assert rows("reporting_costs")[0]["review_revision"] == 2
    record_extraction(invoice.document_id, candidate)
    assert len(rows("reporting_costs")) == 1 and len(rows("reporting_usage")) == 1
    candidate.sections[0].gross_minor += 1
    before = read_report()
    with pytest.raises(ValidationError):
        ledger["correct"](approved, candidate)
    assert read_report() == before


def test_exact_duplicates_and_different_file_identity_conflicts_do_not_repeat_reports(
    ledger, tmp_path
):
    vendor = ledger["vendor"]
    vendor.default_property = ledger["houses"][0]
    vendor.save()
    VendorIssuerIdentifier.objects.create(vendor=vendor, kind="vat", value="SE000000999901")
    VendorLayoutFamily.objects.create(vendor=vendor, family="layout_02")
    pages = shared_supply()
    pages[0].append("VAT-nr SE000000999901")
    path = write_pdf(tmp_path / "synthetic-shared.pdf", pages)
    candidate = layout_02.parse(read_pdf(path))
    with path.open("rb") as source:
        document, duplicate = ingest_pdf(source, filename="house-one/synthetic.pdf")
    assert not duplicate
    invoice = Invoice.objects.get(document=document)
    approve_review(
        invoice.pk,
        expected_revision=0,
        candidate=candidate,
        vendor=vendor,
        section_properties={
            section.section_id: house
            for section, house in zip(candidate.sections, ledger["houses"], strict=True)
        },
        actor=ledger["actor"],
        extraction=document.extractions.latest("revision"),
    )
    before = read_report()
    with path.open("rb") as source:
        repeated, duplicate = ingest_pdf(source, filename="house-two/renamed.pdf")
    assert duplicate and repeated.pk == document.pk and read_report() == before
    pages[0].append("Wholly synthetic alternate file with the same invoice identity")
    changed = write_pdf(tmp_path / "synthetic-conflict.pdf", pages)
    with changed.open("rb") as source:
        conflict, duplicate = ingest_pdf(source, filename="synthetic-conflict.pdf")
    assert not duplicate and conflict.pk != document.pk
    assert Invoice.objects.get(document=conflict).status == "review"
    assert len(rows("reporting_invoices")) == 1
    assert len(rows("reporting_costs")) == len(rows("reporting_usage")) == 2
    assert read_report() == before


def test_documented_sql_examples_preserve_totals_and_periods_in_plain_sqlite(ledger):
    first, second = ledger["houses"]
    ledger["make"](
        [
            allocation(first, usages=[usage(100_125)]),
            allocation(first, service="electricity_supply", usages=[usage(99_000, basis="billed")]),
            allocation(
                second,
                service="water",
                net=-1000,
                usages=[usage(-1250, utility="water", basis="reversal")],
            ),
        ],
        rounding=42,
    )
    configured = PropertyService.objects.create(
        property=first, service="water", start_month=date(2024, 2, 1), end_month=date(2024, 2, 1)
    )
    ServiceVendorAssignment.objects.create(
        property_service=configured,
        vendor=ledger["vendor"],
        start_month=date(2024, 2, 1),
        end_month=date(2024, 2, 1),
    )
    VendorBillingSchedule.objects.create(
        vendor=ledger["vendor"], start_month=date(2024, 2, 1), first_expected_month=date(2024, 2, 1)
    )
    reason = "Synthetic vendor confirmed no invoice was sent."
    ServiceInvoiceException.objects.create(
        property_service=configured,
        vendor=ledger["vendor"],
        month=date(2024, 2, 1),
        reason=reason,
    )
    sql = Path("docs/reporting-examples.sql").read_text(encoding="utf-8")
    results, statement = [], ""
    with reporting_reader() as reader:
        for line in sql.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                results.append([dict(row) for row in reader.execute(statement)])
                statement = ""
    assert not statement.strip() and len(results) == 9
    assert sum(row["gross_minor"] for row in results[0]) == 23_750
    assert results[1][0]["gross_minor"] == 25_000
    assert results[2][0]["quantity_milli"] == -1250
    assert results[3][0]["quantity_milli"] == 100_125
    assert results[4] == []
    assert results[5][0]["allocated_gross_minor"] + results[5][0]["rounding_minor"] == 23_792
    assert results[5][0]["reconciles"] == 1
    assert results[6] == results[7] == []
    assert results[8] == [
        {
            "expected_month": "2024-02-01",
            "vendor_name": ledger["vendor"].name,
            "exception_reason": reason,
        }
    ]


def test_reader_is_read_only_and_holds_one_snapshot_during_normal_approval_writes(ledger):
    invoice = ledger["make"]([allocation(ledger["houses"][0], usages=[usage(100_000)])])
    candidate = copy.deepcopy(ledger["candidates"][invoice.pk])
    candidate.sections[0].usages[0] = replace(
        candidate.sections[0].usages[0], quantity_milli=120_000
    )
    with reporting_reader() as reader:
        assert reader.execute("SELECT quantity_milli FROM reporting_usage").fetchone()[0] == 100_000
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("UPDATE bills_invoice SET reference = 'SYNTHETIC-UNAUTHORIZED'")
        with transaction.atomic():
            ledger["correct"](invoice, candidate)
            assert read_report()["consumption"][0]["quantity_milli"] == 100_000
        assert reader.execute("SELECT quantity_milli FROM reporting_usage").fetchone()[0] == 100_000
        assert read_report()["consumption"][0]["quantity_milli"] == 120_000
    with reporting_reader() as reader:
        with pytest.raises(sqlite3.OperationalError, match="view"):
            reader.execute("DELETE FROM reporting_usage")


def test_reports_require_login_reject_post_and_never_cache(client, ledger):
    url = reverse("bills:reports")
    assert client.get(url).status_code == 302
    client.force_login(ledger["actor"])
    response = client.get(url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert b"No approved costs" in response.content
    assert client.post(url).status_code == 405


def test_invoice_date_filters_are_inclusive_and_combine_with_allocations(client, ledger):
    first, second = ledger["houses"]
    wanted = ledger["make"](
        [allocation(first, service="water"), allocation(first, service="waste")],
        invoice_date=date(2024, 3, 5),
    )
    ledger["make"]([allocation(first, service="water")], invoice_date=date(2024, 3, 4))
    ledger["make"]([allocation(second, service="water")], invoice_date=date(2024, 3, 5))
    ledger["make"]([allocation(first, service="waste")], invoice_date=date(2024, 3, 6))
    client.force_login(ledger["actor"])
    filters = {
        "property": first.pk,
        "service": "water",
        "date_from": "2024-03-05",
        "date_to": "2024-03-05",
    }
    response = client.get(reverse("bills:invoices"), filters)
    assert [row.pk for row in response.context["page"]] == [wanted.pk]
    # Both allocations remain visible under one property heading.
    body = response.content.decode()
    assert body.count(f"<strong>{first.name}</strong>") == 1
    assert "Water" in body and "Waste" in body
    assert (
        client.get(reverse("bills:invoices"), {"date_to": "2024-03-04"})
        .context["page"]
        .paginator.count
        == 1
    )
    invalid = client.get(
        reverse("bills:invoices"), {"date_from": "2024-03-06", "date_to": "2024-03-05"}
    )
    assert invalid.status_code == 400 and invalid.context["form"].errors
    assert invalid.context["page"].paginator.count == 0


def test_report_filters_separate_invoice_dates_from_whole_usage_periods(client, ledger):
    first, second = ledger["houses"]
    ledger["make"](
        [allocation(first, usages=[usage()]), allocation(second, usages=[usage(200_000)])]
    )
    client.force_login(ledger["actor"])
    query = {"property": first.pk, "date_from": "2024-02-15", "date_to": "2024-02-15"}
    costs = client.get(reverse("bills:reports_costs"), query)
    assert costs.status_code == 200
    assert costs.context["categories"] == []
    assert b"No approved costs" in costs.content
    consumption = client.get(reverse("bills:reports_consumption"), query)
    assert consumption.context["consumption"][0]["quantity_milli"] == 100_125
    assert len(consumption.context["consumption"]) == 1
    costs = client.get(
        reverse("bills:reports_costs"), {"date_from": "2024-03-01", "date_to": "2024-03-05"}
    )
    consumption = client.get(
        reverse("bills:reports_consumption"), {"date_from": "2024-03-01", "date_to": "2024-03-05"}
    )
    assert consumption.context["consumption"] == []
    assert [category["category"] for category in costs.context["categories"]] == ["electricity"]


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2024, 1, 15), (date(2023, 12, 1), date(2023, 12, 31))),
        (date(2024, 3, 1), (date(2024, 2, 1), date(2024, 2, 29))),
        (date(2023, 3, 31), (date(2023, 2, 1), date(2023, 2, 28))),
    ],
)
def test_last_month_preset_covers_the_previous_whole_month(today, expected):
    assert _previous_month(today) == expected


@pytest.mark.parametrize(
    "filters",
    [
        {"date_from": "2024-03-05", "date_to": "2024-02-01"},
        {"date_from": "invalid"},
        {"property": "999999"},
    ],
)
def test_invalid_report_filters_show_errors_and_no_totals(client, ledger, filters):
    ledger["make"]([allocation(ledger["houses"][0], usages=[usage()])])
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"), filters)
    assert response.status_code == 400 and response.context["form"].errors
    assert b"report-total" not in response.content


def test_report_issues_link_to_invoice_review_and_source_and_escape_configured_names(
    client, ledger
):
    house = ledger["houses"][0]
    house.name = "Synthetic <script>house</script>"
    house.save()
    ledger["make"]([allocation(house, usages=[usage()])])
    ledger["make"](
        [allocation(house, service="electricity_supply", usages=[usage(start=date(2024, 1, 1))])]
    )
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_consumption"))
    body = response.content.decode()
    assert response.context["issues"][0]["selection_reason"] == "partial_network_coverage"
    assert (
        "Synthetic &lt;script&gt;house&lt;/script&gt;" in body and "Synthetic <script>" not in body
    )
    assert "2024-01-01 – 2024-02-29" in body
    issue = response.context["issues"][0]
    assert reverse("bills:invoice", args=[issue["invoice_id"]]) in body
    assert reverse("bills:review", args=[issue["document_id"]]) in body
    assert f"{reverse('bills:source_view', args=[issue['document_id']])}#page=1" in body


def test_report_database_failure_shows_retry_feedback_without_partial_totals(
    client, ledger, monkeypatch
):
    def fail(**kwargs):
        raise sqlite3.OperationalError("Synthetic unavailable database")

    monkeypatch.setattr("bills.views.read_overview_report", fail)
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"))
    assert response.status_code == 503 and b"Reports are unavailable" in response.content
    assert response.context["unavailable"] is True


class SchemaOverrideReader:
    """Serve a doctored view definition while delegating data reads."""

    def __init__(self, delegate, definition):
        self.delegate = delegate
        self.definition = definition

    def execute(self, sql, params=()):
        if "sqlite_schema" in sql:
            definition = self.definition

            class SchemaResult:
                def fetchone(self):
                    return (definition,)

            return SchemaResult()
        return self.delegate.execute(sql, params)


def test_house_filter_injection_rejects_anchor_after_the_positives_cte(ledger):
    house, other = ledger["houses"]
    ledger["make"]([allocation(house, usages=[usage()])])
    with reporting_reader() as reader:
        installed = reader.execute(
            "SELECT sql FROM sqlite_schema WHERE type='view' AND name=?",
            ["reporting_electricity_selection"],
        ).fetchone()[0]
        # The installed definition injects the house filter into its source CTE.
        snapshot = ReportingSnapshot(
            SchemaOverrideReader(reader, installed), {"property_id": [house.pk]}
        )
        assert [row["property_id"] for row in snapshot.facts("selection")] == [house.pk]
        snapshot = ReportingSnapshot(
            SchemaOverrideReader(reader, installed), {"property_id": [other.pk]}
        )
        assert snapshot.facts("selection") == []
        # A definition whose only anchor sits after the positives CTE is rejected.
        reordered = (
            "CREATE VIEW reporting_electricity_selection AS "
            "WITH positives AS (SELECT 1 AS one), "
            "electricity AS (SELECT * FROM reporting_usage WHERE utility = 'electricity') "
            "SELECT * FROM electricity"
        )
        snapshot = ReportingSnapshot(
            SchemaOverrideReader(reader, reordered), {"property_id": [house.pk]}
        )
        with pytest.raises(RuntimeError, match="Unsupported canonical electricity selection"):
            snapshot.facts("selection")


def test_surviving_intervals_pairs_credits_like_the_selection_view():
    def row(quantity, usage_id, **changes):
        base = {
            "property_id": 1,
            "vendor_id": 2,
            "utility": "electricity",
            "source_service": "electricity_network",
            "unit": "kWh",
            "subcategory": "",
            "period_start": "2024-02-01",
            "period_end": "2024-03-01",
            "quantity_milli": quantity,
            "invoice_date": "2024-03-05",
            "invoice_id": usage_id,
            "usage_id": usage_id,
        }
        return {**base, **changes}

    # Unit or subcategory differences do not block an exact signed cancellation.
    surviving, unmatched = surviving_intervals(
        [row(100_000, 1), row(-100_000, 2, subcategory="electricity_network")]
    )
    assert surviving == [] and unmatched == 0
    surviving, unmatched = surviving_intervals([row(100_000, 1), row(-100_000, 2, unit="Wh")])
    assert surviving == [] and unmatched == 0
    # A different quantity or period still does not cancel.
    surviving, unmatched = surviving_intervals([row(100_000, 1), row(-90_000, 2)])
    assert [item["usage_id"] for item in surviving] == [1] and unmatched == 1
    surviving, unmatched = surviving_intervals(
        [row(100_000, 1), row(-100_000, 2, period_start="2024-01-01", period_end="2024-02-01")]
    )
    assert [item["usage_id"] for item in surviving] == [1] and unmatched == 1


def test_surviving_intervals_keep_other_utility_fractions_apart():
    def row(quantity, usage_id, subcategory):
        return {
            "property_id": 1,
            "vendor_id": 2,
            "utility": "waste",
            "source_service": "waste",
            "unit": "kg",
            "subcategory": subcategory,
            "period_start": "2024-02-01",
            "period_end": "2024-03-01",
            "quantity_milli": quantity,
            "invoice_date": "2024-03-05",
            "invoice_id": usage_id,
            "usage_id": usage_id,
        }

    # Same vendor, property, period and magnitude, but a different waste fraction.
    surviving, unmatched = surviving_intervals(
        [row(10_000, 1, "matavfall"), row(-10_000, 2, "restavfall")]
    )
    assert [item["usage_id"] for item in surviving] == [1] and unmatched == 1
    # An identical fraction still cancels.
    surviving, unmatched = surviving_intervals(
        [row(10_000, 1, "matavfall"), row(-10_000, 2, "matavfall")]
    )
    assert surviving == [] and unmatched == 0


def test_bounded_query_applies_the_limit_before_loading_rows(monkeypatch):
    import bills.reporting_data as reporting_data

    statements = []

    class StubReader:
        def execute(self, sql, params):
            statements.append(sql)
            return [{"value": value} for value in range(5)]

    monkeypatch.setattr(reporting_data, "MAX_FACTS", 2)
    with pytest.raises(ReportTooBroad, match="100,000 analytical source facts"):
        reporting_data.bounded_query(StubReader(), "SELECT value FROM reporting_usage", [])
    assert statements[-1].endswith("LIMIT 3")


def test_read_report_bounds_breakdown_issues_and_billed_power(ledger, monkeypatch):
    import bills.reporting_data as reporting_data

    house = ledger["houses"][0]
    for _ in range(3):
        ledger["make"]([allocation(house, usages=[usage()])])
    assert len(read_report()["issues"]) == 3
    monkeypatch.setattr(reporting_data, "MAX_FACTS", 2)
    with pytest.raises(ReportTooBroad, match="100,000 analytical source facts"):
        read_report()


def spy_on_snapshot(monkeypatch):
    """Record every statement a section reader sends through its snapshot."""
    statements = []
    original = ReportingSnapshot.execute

    def record(self, sql, params=()):
        statements.append(sql)
        return original(self, sql, params)

    monkeypatch.setattr(ReportingSnapshot, "execute", record)
    return statements


def test_monthly_cost_series_sums_invoice_dates_and_keeps_a_credit_in_its_month(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house)], invoice_date=date(2024, 1, 15))
    ledger["make"]([allocation(house)], invoice_date=date(2024, 2, 10))
    ledger["make"]([allocation(house, net=-10_000)], invoice_date=date(2024, 2, 20), kind="credit")
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"), {"date_to": "2024-12-31"})
    category = response.context["categories"][0]
    january, february = category["monthly"][0], category["monthly"][1]
    assert [value["gross_minor"] for value in january["values"]] == [None, None, 12_500]
    assert [value["gross_minor"] for value in february["values"]] == [None, None, 0]
    assert february["values"][-1]["state"] == "zero"
    assert category["gross_minor"] == 12_500


def test_averages_divide_by_covered_months_instead_of_invoice_count(client, ledger):
    house = ledger["houses"][0]
    ledger["make"](
        [allocation(house, net=30_000, start=date(2024, 1, 1), end=date(2024, 4, 1))],
        invoice_date=date(2024, 4, 5),
    )
    ledger["make"](
        [
            allocation(
                house, service="water", net=120_000, start=date(2024, 1, 1), end=date(2025, 1, 1)
            )
        ],
        invoice_date=date(2024, 12, 31),
    )
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"), {"date_to": "2024-12-31"})
    cards = {card["category"]: card for card in response.context["cards"]}
    quarterly, annual = cards["electricity"]["years"][-1], cards["water"]["years"][-1]
    assert (quarterly["months"], quarterly["gross_minor"], quarterly["average_minor"]) == (
        3,
        37_500,
        12_500,
    )
    assert (annual["months"], annual["gross_minor"], annual["average_minor"]) == (
        12,
        150_000,
        12_500,
    )


def test_an_unknown_gross_amount_makes_the_total_and_average_unknown(client, ledger):
    house = ledger["houses"][0]
    invoice = ledger["make"]([allocation(house, net=30_000, start=date(2024, 1, 1))])
    with editable_allocations(invoice):
        BillingSection.objects.filter(invoice=invoice).update(
            net_minor=None, vat_minor=None, gross_minor=None
        )
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"), {"date_to": "2024-12-31"})
    card = response.context["cards"][0]
    current = card["years"][-1]
    assert current["state"] == "unknown"
    assert current["gross_minor"] is None and current["average_minor"] is None
    assert card["change"]["comparable"] is False
    assert "unknown_amount" in card["change"]["reasons"]
    assert card["difference"] is None


def test_three_year_cards_cut_the_baseline_like_the_partial_focus_year(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service="water")], invoice_date=date(2024, 3, 5))
    ledger["make"](
        [
            allocation(
                house,
                service="water",
                start=date(2023, 2, 1),
                end=date(2023, 3, 1),
            )
        ],
        invoice_date=date(2023, 3, 5),
    )
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"), {"date_to": "2024-12-31"})
    card = response.context["cards"][0]
    earlier, previous, current = card["years"]
    assert (current["year"], current["date_to"]) == (2024, date(2024, 3, 5))
    assert (previous["year"], previous["date_to"]) == (2023, date(2023, 3, 5))
    assert earlier["state"] == "absent" and earlier["gross_minor"] is None
    assert (current["gross_minor"], previous["gross_minor"]) == (12_500, 12_500)
    assert card["change"]["comparable"] is False
    assert card["change"]["reasons"] == ["invoice_coverage_incomplete"]
    assert card["change"]["reason_labels"] == ["Bill coverage is incomplete or unknown"]
    assert card["difference"] == 0


def test_the_card_states_the_focus_year_difference_against_the_previous_year(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service="water", net=30_000)], invoice_date=date(2024, 3, 5))
    ledger["make"]([allocation(house, service="water", net=20_000)], invoice_date=date(2023, 3, 5))
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"), {"date_to": "2024-12-31"})
    card = response.context["cards"][0]
    previous, current = card["years"][-2:]
    assert (previous["gross_minor"], current["gross_minor"]) == (25_000, 37_500)
    assert card["difference"] == 12_500
    page = response.content.decode()
    assert "375 SEK<small>+125 SEK against 2023</small>" in page
    assert "÷ " not in page


def test_a_month_without_bills_stays_absent_instead_of_reporting_zero(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house)], invoice_date=date(2024, 1, 15))
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"), {"date_to": "2024-12-31"})
    monthly = response.context["categories"][0]["monthly"]
    assert (monthly[0]["values"][-1]["state"], monthly[0]["values"][-1]["gross_minor"]) == (
        "recorded",
        12_500,
    )
    assert (monthly[1]["values"][-1]["state"], monthly[1]["values"][-1]["gross_minor"]) == (
        "absent",
        None,
    )
    body = response.content.decode()
    rows = {
        month: chunk
        for month, chunk in re.findall(r'<th scope="row">(\w+)</th>(.*?)</tr>', body, re.S)
    }
    assert rows["Jan"].count('class="report-column-bar') == 3
    assert '<td class="report-focus">125</td>' in rows["Jan"]
    assert '<td class="report-focus">–</td>' in rows["Feb"]


def test_category_filter_narrows_the_series_the_cards_and_the_invoice_count(client, ledger):
    house = ledger["houses"][0]
    ledger["make"](
        [
            allocation(house, service="water", net=100),
            allocation(house, service="waste", net=200),
        ]
    )
    client.force_login(ledger["actor"])
    query = {"service": "water", "date_to": "2024-12-31"}
    costs = client.get(reverse("bills:reports_costs"), query)
    assert [category["category"] for category in costs.context["categories"]] == ["water"]
    assert costs.context["period"]["gross_minor"] == 125
    overview = client.get(reverse("bills:reports"), query)
    assert [card["category"] for card in overview.context["cards"]] == ["water"]
    assert overview.context["total_invoices"] == 1


def test_the_category_bars_add_up_to_the_category_total(client, ledger):
    first, second = ledger["houses"]
    ledger["make"]([allocation(first), allocation(second)])
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"), {"date_to": "2024-12-31"})
    category = response.context["categories"][0]
    assert category["gross_minor"] == 25_000
    assert (
        sum(value["gross_minor"] or 0 for bar in category["monthly"] for value in bar["values"])
        == 25_000
    )
    body = response.content.decode()
    assert 'class="report-bars"' in body and "report-detail" not in body


def test_the_undated_unit_cost_block_keeps_whole_periods_under_a_narrow_preset(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, usages=[usage(100_000)])], invoice_date=date(2024, 3, 5))
    client.force_login(ledger["actor"])
    query = {
        "property": house.pk,
        "service": "electricity",
        "date_from": "2024-03-05",
        "date_to": "2024-03-05",
    }
    response = client.get(reverse("bills:reports_costs"), query)
    assert response.status_code == 200
    groups = read_unit_costs(filters={"property_id": [house.pk], "category": "electricity"})[
        "groups"
    ]
    assert len(groups) == 1
    assert groups[0]["rate_minor_per_unit"] == "125"
    assert (groups[0]["period_start"], groups[0]["last_billed_day"]) == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )


def test_the_overview_and_waste_pages_never_read_the_selection_view(client, ledger, monkeypatch):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service="waste", usages=[usage(1000, utility="waste")])])
    ledger["make"]([allocation(house, usages=[usage()])])
    client.force_login(ledger["actor"])
    statements = spy_on_snapshot(monkeypatch)
    client.get(reverse("bills:reports"))
    client.get(reverse("bills:reports_waste"))
    assert not [
        statement
        for statement in statements
        if "reporting_electricity_selection" in statement
        or "reporting_electricity_usage" in statement
    ]
    statements.clear()
    client.get(reverse("bills:reports_consumption"))
    assert (
        len(
            [
                statement
                for statement in statements
                if "reporting_electricity_selection" in statement
            ]
        )
        == 1
    )


def test_the_selection_cache_follows_writes_renames_and_property_scopes(ledger):
    first, second = ledger["houses"]
    ledger["make"]([allocation(first, usages=[usage()])])
    filters = report_filters(None, None, None, None)
    SELECTION_CACHE.clear()
    before = read_consumption_page(filters=filters)
    assert len(SELECTION_CACHE) == 1
    ((key, entry),) = SELECTION_CACHE.items()
    assert key[1] == ()
    again = read_consumption_page(filters=filters)
    assert SELECTION_CACHE[key] is entry
    assert again["consumption"] == before["consumption"]

    ledger["make"](
        [allocation(first, usages=[usage(start=date(2024, 3, 1), end=date(2024, 4, 1))])]
    )
    grown = read_consumption_page(filters=filters)
    assert SELECTION_CACHE[key] is not entry
    assert grown["consumption"][0]["quantity_milli"] == 200_250

    first.name = "Synthetic renamed house"
    first.save()
    renamed = read_consumption_page(filters=filters)
    assert {row["property_name"] for row in renamed["consumption"]} == {"Synthetic renamed house"}

    read_consumption_page(filters=report_filters(first.pk, None, None, None))
    read_consumption_page(filters=report_filters(second.pk, None, None, None))
    assert len([key for key in SELECTION_CACHE if key[1] in ((), (first.pk,), (second.pk,))]) >= 3


@pytest.mark.parametrize("name", ["reports_costs", "reports_consumption", "reports_waste"])
def test_every_report_section_requires_login_rejects_post_and_never_caches(client, ledger, name):
    url = reverse(f"bills:{name}")
    assert client.get(url).status_code == 302
    client.force_login(ledger["actor"])
    response = client.get(url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert client.post(url).status_code == 405


def test_nav_links_keep_the_period_and_property_but_drop_the_category(client, ledger):
    house = ledger["houses"][0]
    client.force_login(ledger["actor"])
    response = client.get(
        reverse("bills:reports_costs"),
        {
            "service": "water",
            "property": house.pk,
            "date_from": "2024-01-01",
            "date_to": "2024-12-31",
        },
    )
    nav = response.content.decode().split('class="report-nav"', 1)[1].split("</nav>", 1)[0]
    assert "service=" not in nav
    assert f"property={house.pk}" in nav and "date_from=2024-01-01" in nav
    assert nav.count('aria-current="page"') == 1
    assert reverse("bills:reports_costs") + "?" in nav


def test_a_requested_date_from_does_not_invert_the_baseline_windows(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, service="water")], invoice_date=date(2024, 3, 5))
    ledger["make"]([allocation(house, service="water")], invoice_date=date(2023, 3, 5))
    client.force_login(ledger["actor"])
    response = client.get(
        reverse("bills:reports"), {"date_from": "2024-01-01", "date_to": "2024-12-31"}
    )
    card = response.context["cards"][0]
    assert card["years"][1]["date_from"] == date(2023, 1, 1)
    assert card["years"][1]["gross_minor"] == 12_500
    assert card["change"]["reasons"] == ["invoice_coverage_incomplete"]


def test_the_month_divisor_counts_billed_months_not_the_invoice_span(client, ledger):
    house = ledger["houses"][0]
    ledger["make"](
        [
            allocation(
                house,
                service="water",
                net=120_000,
                start=date(2024, 1, 1),
                end=date(2025, 1, 1),
            )
        ],
        invoice_date=date(2024, 12, 31),
    )
    ledger["make"]([allocation(house, service="water", net=100)], invoice_date=date(2024, 4, 5))
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"))
    assert response.context["period"]["months"] == 12
    assert response.context["categories"][0]["months"] == 12
    assert response.context["categories"][0]["average_minor"] == 12_510


def test_a_month_bar_outside_its_year_window_stays_absent(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house)], invoice_date=date(2024, 6, 15))
    ledger["make"]([allocation(house)], invoice_date=date(2023, 9, 10))
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"))
    monthly = response.context["categories"][0]["monthly"]
    assert monthly[8]["values"][1]["state"] == "absent"
    assert monthly[8]["values"][1]["gross_minor"] is None
    assert monthly[5]["values"][2]["gross_minor"] == 12_500


def test_a_cost_page_does_not_compute_the_unit_cost_block(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house, usages=[usage(100_000)])], invoice_date=date(2024, 3, 5))
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports_costs"))
    assert "unit_costs" not in response.context
    assert "2024-02-01 – 2024-02-29" not in response.content.decode()


def test_a_zero_baseline_keeps_the_absolute_change_without_a_percentage(client, ledger):
    house = ledger["houses"][0]
    ledger["make"]([allocation(house)], invoice_date=date(2024, 3, 5))
    ledger["make"]([allocation(house, net=-10_000)], invoice_date=date(2023, 3, 5), kind="credit")
    client.force_login(ledger["actor"])
    response = client.get(reverse("bills:reports"))
    card = response.context["cards"][0]
    assert card["years"][1]["state"] == "recorded" and card["years"][1]["gross_minor"] == -12_500
    zero_baseline = comparison_value(12_500, 0, [])
    assert zero_baseline["comparable"] is True and zero_baseline["percentage_change"] is None
    assert "None%" not in response.content.decode()
