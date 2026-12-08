import sqlite3
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Prefetch, Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from filelock import Timeout

from . import parser_profiles
from .analytics_reporting import read_costs_report, read_overview_report, shift_year
from .categories import CATEGORY_LABELS
from .content_review import CONTENT_REVIEW_STATES
from .deleting import StaleDeletionError, deletion_token
from .deleting import delete_document as remove_document
from .forms import (
    BulkReparseForm,
    CoverageFilterForm,
    DeleteDocumentForm,
    DocumentFilterForm,
    InvoiceFilterForm,
    InvoiceNotSentForm,
    ReparseForm,
    ReportFilterForm,
    UploadForm,
)
from .invoice_coverage import mark_invoice_not_sent, read_invoice_coverage
from .invoice_folders import invoice_folders
from .manual_entries import create_manual_entry
from .models import BillingSection, Document, Invoice
from .parser_health import missing_vendor_formats
from .parser_profiles import installed_profile, latest_attempts, short_fingerprint, stale_documents
from .parsing import registry
from .parsing.api import API_VERSION
from .presentation import (
    extraction_source,
    extraction_summary,
    load_errors,
    parser_directory,
    parser_gate,
    parser_health,
    parser_state,
    proposal_differences,
    recorded_routing,
    review_summary,
    stored_evidence,
    warning_details,
)
from .processing import parse_document
from .releases import update_available
from .reporting import read_consumption_page, read_waste_page, report_filters
from .review_edits import REVIEW_LIMITS
from .review_forms import ReviewForms
from .reviewing import ReviewContext, attempt_warnings, current_review_context, pending_attempt
from .services import (
    StaleReviewError,
    approve_document_review,
    discard_manual_entry,
    invoice_for_review,
    invoice_identity_conflicts,
)
from .storage import ingest_pdf, open_original, retry_document
from .waste_reporting import ReportTooBroad


@never_cache
@require_GET
def release_status(request):
    return JsonResponse({"update_available": update_available()})


@never_cache
def home(request):
    return redirect("bills:invoices")


@never_cache
@require_http_methods(["GET", "POST"])
def upload(request):
    if request.method == "GET":
        return redirect(f"{reverse('bills:documents')}#upload")
    form = UploadForm(request.POST, request.FILES)
    status = 400
    if form.is_valid():
        file = form.cleaned_data["pdf"]
        try:
            document, duplicate = ingest_pdf(file, filename=file.name)
            messages.info(request, "This PDF is already stored." if duplicate else "PDF uploaded.")
            return redirect("bills:document", pk=document.pk)
        except ValidationError as exc:
            form.add_error("pdf", exc)
            status = 400
        except OSError, DatabaseError, Timeout:
            form.add_error(
                None, "Storage is unavailable. Try again; completed uploads can be recovered."
            )
            status = 503
    return _documents_response(request, upload_form=form, status=status)


@never_cache
@require_POST
def manual_invoice(request):
    "Create a reviewable invoice with no original PDF, for older paper or ledger data."
    document, _ = create_manual_entry()
    messages.info(request, "Enter the invoice values from the paper or ledger.")
    return redirect("bills:review", pk=document.pk)


@never_cache
@require_POST
def cancel_manual_entry(request, pk):
    try:
        discard_manual_entry(pk)
    except Document.DoesNotExist:
        raise Http404("Manual entry not found.") from None
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("bills:document", pk=pk)
    except OSError, DatabaseError, Timeout:
        messages.error(request, "Deletion is unavailable. The entry was retained; try again.")
        return redirect("bills:document", pk=pk)
    messages.success(request, "Unfinished manual entry deleted.")
    return redirect("bills:documents")


@never_cache
@require_http_methods(["GET", "POST"])
def delete_document(request, pk):
    source = get_object_or_404(Document, pk=pk)
    form = DeleteDocumentForm(
        request.POST if request.method == "POST" else None,
        initial={"token": deletion_token(source)},
    )
    status = 200
    if request.method == "POST":
        if form.is_valid():
            try:
                cleaned_up = remove_document(pk, token=form.cleaned_data["token"])
            except Document.DoesNotExist:
                raise Http404("Document not found.") from None
            except StaleDeletionError as exc:
                form.add_error(None, exc)
                status = 409
            except ValidationError as exc:
                form.add_error(None, exc)
                status = 400
            except OSError, DatabaseError, Timeout:
                form.add_error(
                    None, "Deletion is unavailable. The document was retained; try again."
                )
                status = 503
            else:
                if cleaned_up:
                    messages.success(request, "Document deleted.")
                else:
                    messages.warning(
                        request,
                        "Document deleted. PDF cleanup is pending; uploading again will retry it.",
                    )
                return redirect("bills:documents")
        else:
            status = 400
    return render(
        request,
        "bills/delete_document.html",
        {
            "document": source,
            "form": form,
            "invoices": source.invoices.select_related("vendor").order_by("pk"),
            "stale": status == 409,
        },
        status=status,
    )


@never_cache
@require_GET
def documents(request):
    return _documents_response(request)


def _documents_response(request, *, upload_form=None, status=200):
    query = request.GET.copy()
    parser_filter = request.GET.get("parser") == parser_profiles.STALE
    if not parser_filter:
        # The stale set is dominated by approved and READY documents, so the default
        # attention filter would hide exactly the rows a parser change invalidated.
        query.setdefault("processing", DocumentFilterForm.ATTENTION)
    form = DocumentFilterForm(query)
    records = Document.objects.order_by("-created_at", "-pk")
    if form.is_valid():
        processing = form.cleaned_data["processing"]
        if processing == DocumentFilterForm.ATTENTION:
            records = records.filter(
                Q(
                    state__in=[
                        *CONTENT_REVIEW_STATES,
                        Document.State.PENDING,
                        Document.State.PROCESSING,
                    ]
                )
                | Q(state=Document.State.READY, storage_state=Document.StorageState.INBOX)
                | Q(
                    storage_state__in=[
                        Document.StorageState.PENDING,
                        Document.StorageState.PUBLISHING,
                        Document.StorageState.FAILED,
                    ]
                )
                | ~Q(storage_error="")
                | ~Q(staging_path="")
                | ~Q(publication_path="")
            )
        elif processing:
            records = records.filter(state=processing)
        if parser_filter:
            records = stale_documents(records)
    else:
        records = records.none()
        status = max(status, 400)
    page = Paginator(records, 50).get_page(request.GET.get("page"))
    rows = list(page.object_list)
    page.object_list = rows
    attempts = latest_attempts(rows)
    for record in rows:
        record.parser_state = parser_state(attempts.get(record.pk))
    for key in ("page", "upload", "storage"):
        query.pop(key, None)
    return render(
        request,
        "bills/documents.html",
        {
            "page": page,
            "form": form,
            "attention_only": form.is_valid()
            and form.cleaned_data["processing"] == DocumentFilterForm.ATTENTION,
            "filter_query": query.urlencode(),
            "parser_stale": parser_filter,
            "bulk_limit": BulkReparseForm.MAX_DOCUMENTS,
            "upload_form": upload_form if upload_form is not None else UploadForm(),
            "limit": settings.MAX_PDF_UPLOAD_BYTES,
        },
        status=status,
    )


@never_cache
@require_GET
def document(request, pk):
    source = get_object_or_404(Document, pk=pk)
    attempt = source.extractions.order_by("-revision").first()
    conflicts = {
        other.document_id
        for invoice in source.invoices.all()
        for other in invoice_identity_conflicts(invoice)
    }
    if attempt:
        routing = attempt.candidate.get("routing", {})
        if routing.get("vendor_id") and attempt.candidate.get("reference"):
            conflicts.update(
                Invoice.objects.filter(
                    vendor_id=routing["vendor_id"],
                    reference=attempt.candidate["reference"],
                    kind=routing.get("kind", "invoice"),
                )
                .exclude(document_id=source.pk)
                .values_list("document_id", flat=True)
            )
    invoice = invoice_for_review(pk)
    review = (
        invoice.reviews.get(revision=invoice.review_revision)
        if invoice and invoice.status == Invoice.Status.APPROVED
        else None
    )
    return render(
        request,
        "bills/document.html",
        {
            "document": source,
            "can_discard_manual_entry": source.can_discard_manual_entry,
            "approved": review_summary(review),
            "proposal": extraction_summary(attempt),
            "proposal_reviewed": bool(review) and not pending_attempt(invoice, attempt),
            "invoice": invoice,
            "differences": proposal_differences(invoice, attempt, pending_only=True),
            "extraction_source": extraction_source(attempt),
            "recorded_routing": recorded_routing(attempt) if request.user.is_staff else None,
            "stored_evidence": stored_evidence(attempt) if request.user.is_staff else None,
            "parser_health": parser_health(),
            "reparse_form": ReparseForm(
                initial={"extraction_revision": source.extraction_revision}
            ),
            "conflicts": Document.objects.filter(pk__in=conflicts).order_by("pk"),
        },
    )


@never_cache
@require_GET
def invoices(request):
    invoice_view = "folders" if request.GET.get("view") == "folders" else "list"
    form = InvoiceFilterForm(request.GET)
    records = (
        Invoice.objects.filter(status=Invoice.Status.APPROVED)
        .select_related("vendor", "document")
        .prefetch_related(
            Prefetch(
                "sections",
                queryset=BillingSection.objects.select_related("property").order_by(
                    "property__name", "property_id", "category", "start", "pk"
                ),
            )
        )
        .order_by("-invoice_date", "-pk")
    )
    if form.is_valid():
        if form.cleaned_data["property"]:
            records = records.filter(sections__property=form.cleaned_data["property"]).distinct()
        if form.cleaned_data["vendor"]:
            records = records.filter(vendor=form.cleaned_data["vendor"])
        if form.cleaned_data["date_from"]:
            records = records.filter(invoice_date__gte=form.cleaned_data["date_from"])
        if form.cleaned_data["date_to"]:
            records = records.filter(invoice_date__lte=form.cleaned_data["date_to"])
    else:
        records = records.none()
    query = request.GET.copy()
    query.pop("page", None)
    query["view"] = "list"
    list_query = query.urlencode()
    query["view"] = "folders"
    folders_query = query.urlencode()
    query["view"] = invoice_view
    context = {
        "form": form,
        "invoice_view": invoice_view,
        "list_query": list_query,
        "folders_query": folders_query,
        "filter_query": query.urlencode(),
        "clear_view_url": f"{reverse('bills:invoices')}?view={invoice_view}",
    }
    if invoice_view == "folders":
        context.update(invoice_folders(records))
    else:
        context["page"] = Paginator(records, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "bills/invoices.html",
        context,
        status=400 if form.errors else 200,
    )


def _previous_month(today):
    """The whole month before today, because the current one is usually not billed yet."""
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def _report_presets(request, url_name):
    """One period link per preset; custom dates are what the form fields already give."""
    today = datetime.now(UTC).date()
    spans = [
        ("Last month", *_previous_month(today)),
        ("This year", today.replace(month=1, day=1), today),
        ("Last 12 months", shift_year(today, today.year - 1) + timedelta(days=1), today),
        ("3 years", date(today.year - 2, 1, 1), today),
        ("All", None, None),
    ]
    query = request.GET.copy()
    query.pop("page", None)
    presets = []
    for label, start, end in spans:
        target = query.copy()
        target.pop("date_from", None)
        target.pop("date_to", None)
        if start:
            target["date_from"] = start.isoformat()
            target["date_to"] = end.isoformat()
        presets.append(
            {
                "label": label,
                "url": reverse(url_name) + (f"?{target.urlencode()}" if target else ""),
                "active": target.get("date_from") == query.get("date_from")
                and target.get("date_to") == query.get("date_to"),
            }
        )
    return presets


def _category_pills(request, url_name):
    """One pill per cost category; the filter that used to be a select."""
    active = request.GET.get("service") or ""
    pills = []
    for value, label in [(None, "All"), *CATEGORY_LABELS.items()]:
        query = request.GET.copy()
        query.pop("page", None)
        if value:
            query["service"] = value
        else:
            query.pop("service", None)
        pills.append(
            {
                "label": label,
                "url": reverse(url_name) + (f"?{query.urlencode()}" if query else ""),
                "active": active == (value or ""),
            }
        )
    return pills


def _report_page(request, template, url_name, read, *, category=True):
    """One filter toolbar and one shared error path for every report section."""
    form = ReportFilterForm(request.GET)
    if not category:
        form.fields.pop("service")
    context, unavailable, status = {}, False, 200
    if form.is_valid():
        property = form.cleaned_data["property"]
        try:
            context = read(
                filters=report_filters(
                    property.pk if property else None,
                    form.cleaned_data.get("service") or None,
                    form.cleaned_data["date_from"],
                    form.cleaned_data["date_to"],
                )
            )
        except ReportTooBroad as exc:
            form.add_error(None, exc)
            status = 400
        except sqlite3.DatabaseError:
            unavailable, status = True, 503
    else:
        status = 400
    nav = request.GET.copy()
    nav.pop("service", None)
    nav.pop("page", None)
    context.update(
        form=form,
        unavailable=unavailable,
        section=url_name.removeprefix("bills:"),
        clear_url=url_name,
        nav_query=nav.urlencode(),
        presets=_report_presets(request, url_name),
        category_pills=_category_pills(request, url_name),
    )
    return render(request, template, context, status=status)


@never_cache
@require_GET
def reports(request):
    return _report_page(request, "bills/reports.html", "bills:reports", read_overview_report)


@never_cache
@require_GET
def reports_costs(request):
    return _report_page(
        request, "bills/reports_costs.html", "bills:reports_costs", read_costs_report
    )


@never_cache
@require_GET
def reports_consumption(request):
    return _report_page(
        request,
        "bills/reports_consumption.html",
        "bills:reports_consumption",
        read_consumption_page,
        category=False,
    )


@never_cache
@require_GET
def reports_waste(request):
    return _report_page(
        request,
        "bills/reports_waste.html",
        "bills:reports_waste",
        read_waste_page,
        category=False,
    )


@never_cache
@require_GET
def invoice_coverage(request):
    query = request.GET.copy()
    query.setdefault("status", "attention")
    today = datetime.now(UTC).date()
    query.setdefault("date_from", today.replace(month=1, day=1).isoformat())
    query.setdefault("date_to", today.isoformat())
    form = CoverageFilterForm(query)
    context, status = {}, 200
    if form.is_valid():
        property = form.cleaned_data["property"]
        vendor = form.cleaned_data["vendor"]
        try:
            context = read_invoice_coverage(
                property_id=property.pk if property else None,
                vendor_id=vendor.pk if vendor else None,
                service=form.cleaned_data["service"],
                status=form.cleaned_data["status"],
                date_from=form.cleaned_data["date_from"],
                date_to=form.cleaned_data["date_to"],
            )
        except sqlite3.DatabaseError:
            context["unavailable"], status = True, 503
    else:
        status = 400
    context["page"] = Paginator(context.pop("coverage_rows", []), 50).get_page(query.get("page"))
    query.pop("page", None)
    return render(
        request,
        "bills/invoice_coverage.html",
        {"form": form, "filter_query": query.urlencode(), **context},
        status=status,
    )


@never_cache
@permission_required("bills.add_serviceinvoiceexception", raise_exception=True)
@require_http_methods(["GET", "POST"])
def invoice_not_sent(request, property_service_id, vendor_id, month):
    try:
        invoice_month = date.fromisoformat(f"{month}-01")
    except ValueError:
        raise Http404("Invalid invoice month.") from None
    try:
        report = read_invoice_coverage(
            vendor_id=vendor_id, date_from=invoice_month, date_to=invoice_month
        )
    except sqlite3.DatabaseError:
        return render(request, "bills/storage_busy.html", status=503)
    row = next(
        (item for item in report["coverage_rows"] if item["vendor_id"] == vendor_id),
        None,
    )
    if row is None:
        raise Http404("Invoice expectation not found.")
    if property_service_id is not None:
        scoped = next(
            (
                item
                for item in row["required_services"]
                if item["property_service_id"] == property_service_id
            ),
            None,
        )
        if scoped is None:
            raise Http404("Service expectation not found.")
        row = {**row, **scoped}
    parameters = {
        "property": row["property_id"],
        "vendor": vendor_id,
        "service": row["category"],
        "date_from": invoice_month.isoformat(),
        "date_to": invoice_month.isoformat(),
        "status": row["status"],
    }
    parameters = {key: value for key, value in parameters.items() if value is not None}
    back_url = f"{reverse('bills:invoice_coverage')}?{urlencode(parameters)}"
    review_required = row.get("can_confirm_not_sent", False)
    if request.method == "GET" and row["status"] != "missing" and not review_required:
        return redirect(back_url)
    form = InvoiceNotSentForm(
        request.POST if request.method == "POST" else None,
        review_required=review_required,
        initial={
            "reviewed_invoice_id": row["invoice_id"],
            "reviewed_revision": row["invoice_revision"],
        },
    )
    status = 200
    if request.method == "POST":
        status = 400
        if form.is_valid():
            try:
                mark_invoice_not_sent(
                    property_service_id,
                    vendor_id,
                    invoice_month,
                    reason=form.cleaned_data["reason"],
                    reviewed_invoice_id=form.cleaned_data.get("reviewed_invoice_id"),
                    reviewed_revision=form.cleaned_data.get("reviewed_revision"),
                )
            except ValidationError as exc:
                form.add_error(None, exc)
                status = 409
            except DatabaseError, sqlite3.DatabaseError:
                form.add_error(None, "Invoice coverage is unavailable. Try again shortly.")
                status = 503
            else:
                messages.success(request, f"Invoice marked as not sent for {month}.")
                parameters["status"] = "received" if review_required else "not_expected"
                return redirect(f"{reverse('bills:invoice_coverage')}?{urlencode(parameters)}")
    return render(
        request,
        "bills/invoice_not_sent.html",
        {"row": row, "form": form, "back_url": back_url},
        status=status,
    )


@never_cache
@require_GET
def invoice(request, pk):
    record = get_object_or_404(
        Invoice.objects.select_related("vendor", "document", "approved_by").prefetch_related(
            "sections__property", "sections__usages"
        ),
        pk=pk,
    )
    if record.status != Invoice.Status.APPROVED:
        return redirect("bills:document", pk=record.document_id)
    return render(
        request,
        "bills/invoice.html",
        {
            "invoice": record,
            "history": record.reviews.select_related("actor").order_by("-revision"),
        },
    )


def _add_form_error(form, error):
    if hasattr(error, "message_dict"):
        for field, errors in error.message_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _added_row(data, group):
    limits = REVIEW_LIMITS
    if group not in limits:
        raise ValidationError("Choose a valid row to add.")
    try:
        index = int(data[f"{group}-TOTAL_FORMS"])
        if not 0 <= index < limits[group]:
            raise ValueError
    except KeyError, ValueError:
        raise ValidationError("The row limit has been reached; check the existing rows.") from None
    data = data.copy()
    data[f"{group}-TOTAL_FORMS"] = index + 1
    data[f"{group}-{index}-page"] = 1
    if group == "sections":
        data[f"{group}-{index}-section_id"] = f"manual-added-{index}"
    elif group == "identifiers":
        data[f"{group}-{index}-scope"] = "invoice"
    else:
        data[f"{group}-{index}-section"] = data.get("sections-0-section_id", "")
    return data


@never_cache
@require_http_methods(["GET", "POST"])
def review(request, pk):
    source = get_object_or_404(Document, pk=pk)
    context = current_review_context(source, proposal=request.GET.get("proposal") == "latest")
    data, error, status = None, None, 200
    if request.method == "POST":
        data = request.POST
        try:
            context = ReviewContext.from_token(data.get("review_token", ""), pk)
            context.source()
            if data.get("add_row"):
                data = _added_row(data, data["add_row"])
        except ValidationError as exc:
            error, status = exc, 400
            context = current_review_context(source)
    origin = context.source()
    forms = ReviewForms(
        **{key: origin[key] for key in ("values", "properties", "vendor_id", "kind", "warnings")},
        token=context.token(),
        data=data,
    )
    if error:
        _add_form_error(forms.header, error)
    elif request.method == "POST" and not data.get("add_row"):
        if forms.is_valid():
            candidate, properties = forms.candidate()
            try:
                approved = approve_document_review(
                    pk,
                    expected_invoice_id=context.invoice_id,
                    expected_revision=context.review_revision,
                    expected_extraction_revision=context.extraction_revision,
                    candidate=candidate,
                    vendor=forms.header.cleaned_data["vendor"],
                    section_properties=properties,
                    actor=request.user,
                    extraction=origin["extraction"],
                    kind=forms.header.cleaned_data["kind"],
                    note=forms.header.cleaned_data["note"],
                    amount_due_confirmed=forms.header.cleaned_data["amount_due_confirmed"],
                )
                messages.success(
                    request,
                    "Invoice approved." if context.review_revision == 0 else "Correction saved.",
                )
                return redirect("bills:invoice", pk=approved.pk)
            except Document.DoesNotExist:
                raise Http404("Document not found.") from None
            except StaleReviewError as exc:
                _add_form_error(forms.header, exc)
                status = 409
            except ValidationError as exc:
                _add_form_error(forms.header, exc)
                status = 400
            except OSError, DatabaseError, Timeout:
                forms.header.add_error(
                    None,
                    "Storage or database is unavailable. Your entries are retained; retry saving.",
                )
                status = 503
        else:
            status = 400
    current_invoice = invoice_for_review(pk)
    attempt = origin["extraction"] if context.review_id is None else None
    latest_attempt = source.extractions.order_by("-revision").first()
    pending_differences = proposal_differences(current_invoice, latest_attempt, pending_only=True)
    pending_warnings = attempt_warnings(pending_attempt(current_invoice, latest_attempt))
    return render(
        request,
        "bills/review.html",
        {
            "document": source,
            "can_discard_manual_entry": source.can_discard_manual_entry,
            "invoice": current_invoice,
            "review": forms,
            "warnings": origin["warnings"],
            "warning_details": warning_details(
                origin["warnings"], origin["values"].get("sections", []), origin["properties"]
            ),
            "from_proposal": context.review_id is None,
            "differences": (
                proposal_differences(current_invoice, attempt)
                if context.review_id is None
                else pending_differences
            ),
            "has_latest_changes": bool(pending_differences or pending_warnings),
            "extraction_source": extraction_source(origin["extraction"]),
            "parser_health": parser_health(),
            "show_errors": request.method == "POST" and (status != 200 or not data.get("add_row")),
            "stale": status == 409,
        },
        status=status,
    )


@never_cache
@require_GET
@staff_member_required
def parsers(request):
    health = parser_health()
    missing = missing_vendor_formats()
    return render(
        request,
        "bills/parsers.html",
        {
            "health": health,
            "load_errors": load_errors(health["errors"]),
            "profiles": [installed_profile(parser) for parser in registry.parsers()],
            "missing": [
                {
                    "family": row["family"],
                    "vendors": [
                        {
                            "name": vendor.name,
                            "url": reverse("admin:bills_vendor_change", args=[vendor.pk]),
                        }
                        for vendor in row["vendors"]
                    ],
                }
                for row in missing
            ],
            "parser_directory": parser_directory(),
            "gate": parser_gate(health, missing),
            "host_implementation": short_fingerprint(registry.host_implementation_digest()),
            "plugin_set": short_fingerprint(registry.parser_set_digest(settings.APP_VERSION)),
            "api_version": API_VERSION,
            "app_version": settings.APP_VERSION,
        },
    )


@never_cache
@require_POST
def reparse(request, pk):
    source = get_object_or_404(Document, pk=pk)
    if source.source == Document.Source.MANUAL:
        messages.error(request, "Manual entries have no original PDF to re-parse.")
        return redirect("bills:document", pk=pk)
    form = ReparseForm(request.POST)
    if not form.is_valid():
        messages.error(request, "The re-parsing form is invalid; reload the document.")
        return redirect("bills:document", pk=pk)
    try:
        attempt = parse_document(
            pk, force=True, expected_revision=form.cleaned_data["extraction_revision"]
        )
        if attempt is None:
            messages.error(request, "The original is unavailable. Retry storage before re-parsing.")
            return redirect("bills:document", pk=pk)
    except StaleReviewError as exc:
        messages.error(request, exc.messages[0])
        return redirect("bills:document", pk=pk)
    except OSError, DatabaseError, Timeout, ValidationError:
        messages.error(request, "Re-parsing is unavailable. Check storage and retry.")
        return redirect("bills:document", pk=pk)
    messages.info(request, "New extraction is ready for review. Approved values are retained.")
    return redirect("bills:document", pk=pk)


@never_cache
@require_POST
def reparse_documents(request):
    """Re-parse the selected documents with one recorded revision per row.

    The same access policy as `reparse`: any signed-in user who may open a document may
    re-parse it, here or one at a time. Each row carries the revision the list rendered,
    so a selection made before another tab re-parsed a document reports staleness for
    that row instead of overwriting the newer work.
    """
    form = BulkReparseForm(request.POST)
    if not form.is_valid():
        refusals = " ".join(form.errors.get(NON_FIELD_ERRORS) or form.errors.get("documents", []))
        messages.error(request, refusals or "The selection is invalid; reload the documents list.")
        return redirect("bills:documents")
    revisions = form.cleaned_data["revisions"]
    documents = Document.objects.in_bulk(revisions)
    for pk, expected_revision in revisions.items():
        document = documents.get(pk)
        if document is None:
            messages.error(
                request, f"Document {pk}: it is no longer available; reload the documents list."
            )
            continue
        if document.source == Document.Source.MANUAL:
            messages.warning(
                request, f"{document.display_name}: manual entries have no original PDF."
            )
            continue
        try:
            attempt = parse_document(pk, force=True, expected_revision=expected_revision)
        except StaleReviewError:
            messages.error(
                request,
                f"{document.display_name}: a newer extraction exists; reload the documents "
                "list before re-parsing.",
            )
            continue
        except OSError, DatabaseError, Timeout, ValidationError:
            messages.error(
                request, f"{document.display_name}: re-parsing is unavailable; retry storage."
            )
            continue
        if attempt is None:
            messages.error(
                request,
                f"{document.display_name}: the original is unavailable. Retry storage "
                "before re-parsing.",
            )
            continue
        if attempt.error:
            # A read failure still records an attempt; reporting it as ready for review
            # would hide the work the row still needs.
            messages.error(
                request,
                f"{document.display_name}: extraction {attempt.revision} needs attention. "
                f"{attempt.error}",
            )
            continue
        messages.info(
            request,
            f"{document.display_name}: extraction {attempt.revision} is ready for review. "
            "Approved values are retained.",
        )
    return redirect("bills:documents")


@never_cache
@require_POST
def retry_storage(request, pk):
    get_object_or_404(Document, pk=pk)
    try:
        retry_document(pk)
    except Document.DoesNotExist:
        raise Http404("Document not found.") from None
    except OSError, DatabaseError, Timeout, ValidationError:
        messages.error(request, "Storage is unavailable. Check private storage and retry.")
    return redirect("bills:document", pk=pk)


@never_cache
@require_GET
def source(request, pk, download=True):
    document = get_object_or_404(Document, pk=pk)
    if not document.original_path:
        raise Http404("This document has no original PDF.")
    try:
        handle, filename = open_original(pk)
    except OSError, ValidationError, Document.DoesNotExist:
        raise Http404("Original unavailable; retry document storage.") from None
    except Timeout:
        return render(request, "bills/storage_busy.html", status=503)
    response = FileResponse(
        handle, as_attachment=download, filename=filename, content_type="application/pdf"
    )
    response["Cache-Control"] = "private, no-store"
    # Clients that apply CSP to a plugin document treat it as an opaque origin, so the
    # original cannot script or embed at the app origin. A built-in PDF viewer, Chromium's
    # included, ignores this header and relies on its own isolation: defence in depth.
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
