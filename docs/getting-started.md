# Getting started

Start the [local application](#local-application) for evaluation or follow
[production deployment](deployment.md). The image ships no parser code, so install the
reviewed parser directory you need (for example a copy of `docs/examples/parsers/`)
before configuring invoice formats; see [installed parsers](parser-authoring.md#installed-parsers).
Create a staff account, sign in and open **User → Administration**.

## Local application

From the repository root, with Docker running:

```sh
docker compose -f compose.development.yaml up --build -d house-bills
docker compose -f compose.development.yaml exec house-bills python manage.py createsuperuser
docker compose -f compose.development.yaml logs --tail=100 house-bills
```

Open <http://localhost:8001/> and sign in. Set `HOUSE_BILLS_DEV_PORT` in the shell to
change the loopback host port; the container listens on port 8000. The server applies
migrations before starting Django's development reloader. Login and logout use Django's
built-in authentication, with POST and CSRF protection for logout; sign-in rate limiting
is documented in [SECURITY.md](../SECURITY.md#self-hosting). Only staff accounts can use
the admin, subject to model permissions.

Configure houses under **Properties**, then vendors with their identification numbers,
invoice formats and invoice property rules. **Administration** and **Sign out** are in
the header's **User** menu. See [configuration and the data model](data-model.md). The
domain app is `bills`. Sign-in opens **Invoices**, with property, service and
invoice-date filters.

Use **Upload invoice** on **Documents** to choose and upload a PDF directly. Documents
defaults to **Needs attention**; use the status filter to select **All** or **Done**.
Storage problems remain visible in the attention queue. Filters apply when changed;
without JavaScript, use **Apply filters** and the visible PDF upload field.

Choose **Review invoice** on document detail to check a proposal or enter an unsupported
invoice manually. **Invoices** lists approved records; **Open document** leads to review
and correction. See [review and correction](review.md),
[deterministic parsing](parsing.md) and
[uploads and private originals](ingestion.md). **Reports** shows approved service costs
and billed consumption, with property/date filters and electricity source selection. See
[approved reporting](reporting.md). **Missing invoices** checks combined vendor bills
using dated shared billing schedules and their required property services; see
[missing invoices](reporting.md#missing-invoices).

The source checkout is mounted at `/app`. The `development-state` volume holds the
Linux virtualenv, `/state/development/db.sqlite3`, the development secret, temporary
files, test databases and tool caches. Image startup seeds or refreshes the volume's
virtualenv under a lock when the image fingerprint changes. Do not run host-side `uv
sync` against this volume. Tests use `/state/test-state/test.sqlite3`, independently
of development data, and exercise file-backed WAL instead of SQLite's in-memory mode.

Stop the containers while retaining development state:

```sh
docker compose -f compose.development.yaml down
```

An isolated Compose project (`-p house-bills-check`) creates a separate volume for a
clean-start probe. Avoid deleting the normal volume when it contains work to retain.

## Configure the first bill

1. Add each house under **Properties**, then each vendor with its labelled
   organization/VAT identification (kept private), its **Invoice formats** and its
   **Invoice property rules**, or its optional **Default property** — see
   [configure houses and vendors](data-model.md#configure-houses-and-vendors).
2. Add **Property services**, dated **Service vendors** and each vendor's shared
   **Billing schedule**; add **Service cost patterns** for costs that appear on only
   some shared bills — see
   [property services and vendor history](data-model.md#property-services-and-vendor-history).
3. Enable Plast, Kartong and Glas under **Subcategories** when needed — see
   [categories and subcategories](data-model.md#categories-and-subcategories).

Use **Documents → Upload invoice** to preserve a PDF, then **Review and approve invoice**.
Compare reference, dates, totals, property/service allocations and billed consumption
against **View original PDF**; see [review and correction](review.md). Displayed final
days are inclusive; stored periods are
[start-inclusive/end-exclusive](data-model.md#records-and-precision). Consumption has its
own period and basis and is not repeated for each price component.

Resolve warnings and missing fields before approving. Unsupported invoices can be
entered manually in the same form; see
[manual invoices](review.md#manual-invoices-without-an-original). Approval adds records
to **Invoices** and **Reports**; see [approved reporting](reporting.md). Repeated
uploads open the existing document. Corrections retain earlier approvals; re-parsing
proposes changes for explicit acceptance — see
[re-parsing and stale forms](review.md#re-parsing-and-stale-forms).

Configuration is stored in SQLite and survives image replacement. Installation
paths and secrets belong in private environment configuration. Verify
[backup and clean restoration](backup-and-recovery.md) before normal real-data use.
