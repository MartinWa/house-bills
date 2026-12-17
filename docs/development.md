# Development

Run application commands in the Linux development image, including on Windows. All
three image targets link Python 3.14.10 to source-built, checksum-pinned SQLite 3.51.3
and use the same locked application dependencies. The Windows interpreter is not the supported
database runtime.

For the first-run local walkthrough — starting the development container, signing in
and configuring a first bill — see [getting started](getting-started.md#local-application).

## Checks

Build the development target before running the same application checks as CI:

The development Compose service installs `docs/examples/parsers` as its parser directory,
so a local upload parses without extra setup. The image targets themselves contain no
parser code. For authoring, point the same service at a git-ignored directory, because the
tracked examples directory is linted and copied by CI:

```sh
# Development only: authoring parsers happens outside the tracked examples.
# HOUSE_BILLS_DEV_PARSER_PLUGINS=/app/private/parsers
```

```sh
docker compose -f compose.development.yaml build house-bills
docker compose -f compose.development.yaml run --rm house-bills ruff check bills house_bills tests tools docs/api/example.py docs/examples/parsers manage.py
docker compose -f compose.development.yaml run --rm house-bills ruff format --check bills house_bills tests tools docs/api/example.py docs/examples/parsers manage.py
docker compose -f compose.development.yaml run --rm house-bills python tools/check_no_private_data.py
docker compose -f compose.development.yaml run --rm house-bills python manage.py check --database default
docker compose -f compose.development.yaml run --rm house-bills python manage.py makemigrations --check --dry-run
docker compose -f compose.development.yaml run --rm house-bills python manage.py export_api_schema --check
docker compose -f compose.development.yaml run --rm house-bills pytest -q
docker compose -f compose.development.yaml exec -T house-bills python -m tools.check_http
docker compose -f compose.development.yaml exec -T house-bills python manage.py migrate --check
```

The HTTP checks require the development service to be running. The private-data check
fails when a tracked file is private by name (a database, dump, backup, CSV export or
PDF original, an `.env` file, or a directory kept out of the repository) or by content
(host paths, credentials, real email addresses, PNG text and EXIF chunks, JPEG Exif
metadata). Tracked files are read from the git index, so it inspects what a commit would
contain rather than the working copy; image metadata is streamed instead of loaded whole,
and a symlink or an unreadable file is reported instead of followed. A line that
deliberately looks like private data carries the `hygiene: allow` marker. Before
committing, add `--untracked` to scan the files git does not ignore yet from the working
tree as well. The check needs a git work tree and fails with a clear message outside
one:

```sh
docker compose -f compose.development.yaml run --rm house-bills python tools/check_no_private_data.py --untracked
```

Application tests cover synthetic
parser results, authenticated access, CSRF, safe login redirects, the linked SQLite
policy, short IMMEDIATE transactions, concurrent readers/writers, production settings
and missing/pending/locked startup migrations. Domain tests cover integer money and
usage constraints, shared invoices, dated corrections, identity conflicts, preserved
extraction evidence, revision checks, rollback and authenticated configuration forms.
Ingestion tests cover actual upload byte limits, CSRF, exact duplicates, invoice
identity conflicts, shared original publication, collision handling, interruption
recovery, concurrent intake and a coordinated database/original snapshot. Parsing
tests cover issuer recognition, version coexistence, unsupported/ambiguous structures,
partial fields, invalid units/totals, property routing, initial processing concurrency
and re-parsing that preserves approved corrections. Writing and installing parsers is
documented in [parser authoring](parser-authoring.md), which also covers the
[parser result contract](parser-results.md) and the two commands that test a parser
locally, `manage.py parser_try` and `manage.py parser_explain`.
Review tests exercise supported and manual approval through HTTP, signed money and
consumption, explicit row removal, validation feedback, identity conflicts, immutable
evidence, stale extraction/review forms and competing saves, including first manual
entry. The repeatable [Chromium browser check](../tests/browser/README.md) creates a
temporary application instance and covers configuration, all current formats, upload,
duplicates, review, correction, reporting, re-parsing, source privacy and mobile layout.

Cost-total regressions cover ignored fee amounts, independent costs when usage is invalid,
legacy proposals, preserved immutable history and rejection of older review tokens.
A disposable migration test verifies archival of old fee rows, unchanged approvals/usage
and reversal back to the old schema.

Backup tests exercise SQLite snapshots, preserved configuration/history, staged intake,
storage-lock coordination, corruption detection and restoration into a separate directory.

Run Chromium using its separate image and state volume:

```sh
docker compose -f compose.development.yaml build browser
docker compose -f compose.development.yaml run --rm browser python -m tools.run_browser
```

The browser target pins Playwright through `package-lock.json`, obtains Node 24 from a
digest-pinned image and installs Chromium. The normal application and production
targets exclude Node and browser dependencies. Browser setup never uses the normal
development database. CI runs the built browser image without a source mount or
external network access and collects synthetic traces, screenshots and server logs.

`.github/workflows/ci.yml` provides these checks:

- **Checks (Linux)**: locked exports, Ruff, the tracked private-data scan, Django,
  migration drift, clean development startup, production Compose configuration for
  every override combination and synthetic application/parser tests.
- **Browser (Chromium)**: locked npm dependency audit and the isolated browser scenario.
- **Container (Linux)**: actionlint, locked Python dependency audit, production build,
  HTTP/runtime checks and a Trivy audit for fixable high/critical vulnerabilities.

The production probe uses a read-only root filesystem, no network and disposable writable
`/data` and `/tmp`. It exercises Waitress, migration guards, non-root execution,
HTTPS/proxy behavior, static assets, upload, manual review, approval, corrections,
duplicates, reporting and private sources. It also backs up the populated instance and
starts a separate restored instance with migrations disabled. Tests, browser dependencies
and private state must be absent from production. Daily and manual CI rebuilds bypass
the image cache, and a pull request only restores the production cache, so a stale cached
package layer cannot outlive a refresh. Every release build runs without cache, so a
published image is always built from scratch and carries the current OS packages.

Separate **Dependency review**, **zizmor** and **Scorecard** workflows audit dependency
changes, workflow security and repository posture. Actions are pinned by full commit SHA.
Dependabot proposes updates; its patch auto-merge workflow relies on enabled auto-merge and
required-check protections. Enable those repository settings only after the corresponding
GitHub checks exist and pass. Local checks do not establish that GitHub has executed the
workflows.

Repository settings currently in use:

- Squash-only merges, automatic branch deletion, auto-merge and no wiki; Dependabot alerts,
  Dependabot security updates, private vulnerability reporting, immutable releases,
  secret-scanning push protection, SHA-pinned Actions and default code scanning are enabled.
- The `Protect main` ruleset blocks deletion and force-pushes and requires a pull request
  (squash-only, resolved conversations, up-to-date branch) with successful **Checks (Linux)**,
  **Browser (Chromium)**, **Container (Linux)** and **Dependency review** status checks.
- The `Protect release tags` ruleset blocks deleting or moving `X.Y.Z` tags.

Direct pushes to `main` are therefore rejected; push a branch and open a pull request.
The [contributor agreement](../CONTRIBUTING.md#contributor-agreement) is enforced by a
GitHub app rather than a workflow, so it is not part of `ci.yml`; add its status check to
the `Protect main` ruleset when the app is installed.

## Persistence services

`record_extraction()` appends a private proposal with page evidence and parser metadata.
Every successful extraction remains in review; errors can retain partial candidates.
Production parsing also records proposed vendor/property assignments and full
readable page evidence. Unknown, ambiguous and unreadable sources remain visible
review items even when their extraction attempt failed.
Re-parsing never updates approved allocations or usage.

`resolve_section_property()` checks saved mappings for each billing section and returns
its house, the vendor's default property when nothing matches, an unknown assignment
when no default is configured, or a validation error for conflicting keys.

`approve_review()` is the explicit review persistence boundary.
It requires an active authenticated reviewer and the expected review revision. It
validates the proposed headers and allocations, replaces normalized rows atomically,
records a snapshot and increments the revision. A stale request, conflicting approved
identity, invalid unit, unknown property or financial mismatch rolls back the entire
change, preserving previous approvals. A different amount due requires explicit
confirmation and is retained separately from invoice total. Manual proposals, and
manual documents without an extraction attempt, can be approved without a supported
parser.

The web workflow uses `approve_document_review()` to check the observed extraction
revision and invoice identity before calling `approve_review()` in the same short
transaction. A first manual invoice is created and approved atomically. Competing
submissions cannot create another bill for the same original. Signed form context
binds the document, target invoice, observed revisions and immutable source evidence.
Opening a review page or adding a form row does not write billing records.

One document retains at most one invoice. This invariant was confirmed by the owner on
2026-11-18 and is enforced through a uniqueness migration: vendors send one
invoice per PDF and a bundled mailing arrives as separate PDFs, so a combined PDF is
split before upload rather than modeled as multiple invoices. The migration aborts
without changing records if installation data still contains duplicates. Re-parsing
can propose a different reference/vendor/type for that invoice, while its approved
identity and values remain unchanged until accepted. Unchanged row evidence is
retained; manual/changed values carry an explicit manual-review marker, the selected
source page and an unlocated zero bounding box. Extraction attempts and earlier approved
snapshots retain original evidence.

Document review retrieves the document's single invoice directly; no invoice ranking
remains. A single invoice can still allocate several properties, and `shared` folders
and multi-property publication are unaffected by the invariant.

Approval checks each allocation's net plus VAT against its gross total, then allocation
totals and rounding against the header. Explicit demand and waste fraction splits follow
the [parser convention](parsing.md#configuration-and-versions). Usage must match the
allocation category. Electricity consumption uses kWh;
the Effektavgift subcategory (`electricity_demand`) uses billed kW. Water uses m³ and Waste
uses kg; Other can retain kWh, m³ or kg. Billed power remains separate from additive consumption.
Repeated usage for the same section/period/basis is prohibited; overlapping electricity
consumption periods with the same property, source service and basis require review.
Usage reversals and replacements retain their separate bases;
[approved reporting](reporting.md#consumption-and-electricity-selection) selects canonical
electricity without changing approved values.

Model saves perform validation and reject direct edits to approved allocations and
audit history. Row constraints protect low-level writes, but cross-row reconciliation
and revision history depend on the review service. Application code must use this
service for approved changes rather than bulk updates. PDF processing and filesystem
operations stay outside its short IMMEDIATE database transaction.
After approval commits, original publication runs under the shared storage lock;
failed moves preserve approved values and a recoverable publication journal.
See [uploads and private originals](ingestion.md).

Explicit whole-document deletion removes its invoices, allocations, usage, review
revisions and extraction attempts together. The delete form binds the observed invoice
and extraction revisions, and file cleanup resumes from a private deletion receipt.
The removed document's checksum no longer prevents a fresh upload of the same PDF.

Public tests use invented data. Candidate text, identifiers, source paths and approval
snapshots are private database content. Authenticated screens expose reviewed values
and private source PDFs; raw candidate JSON and approval snapshots have no export route.

## Ledger backfill

A bulk backfill of ledger rows uses the same manual-entry service through
`import_ledger_invoices`. Keep source files, exported inputs, plans and repair
artifacts with the private ledger data, outside version control. The command is a
dry run unless `--commit` is supplied; `--export` writes a self-contained input.
Reviewed rows may supply integer `amount_due_minor` independently of the invoice
total, including a known zero. This value survives export/replay and is explicitly
confirmed through normal approval. An unknown supplied amount remains invalid;
incomplete historical records must keep their unknowns in staging.
Inputs and exports with explicit payable amounts use `house-bills-manual-import-input`;
the older `house-bills-ledger-import-input` format remains supported for legacy rows.

Dates default to invoice dates and billing periods default to the vendor's median
invoice-to-period offset. For a payment-dated vendor, explicitly select
`--date-semantics VENDOR=payment`; `VENDOR` can be the ledger name or resolved slug.
Offset mode derives the invoice date using the median invoice-to-due interval
from that vendor's approved original invoices. It fails when no such interval is
available, unless the input supplies `payment_offset_days` (an integer from 1 to
90). For payment-dated vendors, manual entries do not contribute to either
sample. The default invoice-date mode retains its existing period sampling,
which can include approved manual entries.

When a vendor's approved originals consistently bill single calendar months,
offset mode snaps an inferred monthly period to the nearest month boundary and
sets its end to the next month. Multi-month lengths, mid-month or mixed cycles,
and vendors without original samples retain day arithmetic. Corrected offsets
and lengths are pinned in plans and exports, so replay needs no original samples.

Both payment-date modes normalize payments on or after day 25 to a due-date
estimate on the first of the next month; earlier payments use the payment date
as the estimate. This is a fixed final-week heuristic for vendors usually paid
near the start of their due month. It cannot distinguish early and late payments
or describe every vendor's due convention; use payment semantics only for a
reviewed ledger convention that fits it. Offset mode subtracts its pinned or
observed interval from this estimate. The estimate appears in the plan and
review note and does not populate the invoice's `due_date`.

Use `--period-mode VENDOR=calendar` for a vendor that invoices the previous
calendar month. For payment dates, the due month is the payment month, advanced
one month when payment falls on or after day 25. The invoice month is the month
before the due month, and the billed period is the calendar month before the
invoice month. The first day anchors the derived invoice date; the actual issue
day is unknown. For invoice-dated rows, calendar mode retains the supplied invoice
date and bills the previous calendar month. Explicit allocation periods are
always retained; calendar mode takes precedence over `--period` day offsets.

Both options are repeatable and override the row's `date_semantics` and
`period_mode` fields. The defaults preserve existing inputs. Exported inputs pin
these choices and any observed payment and period offsets, so repeats need only
the exported file and reviewer. Calendar exports leave `offset_days` and
`length_days` unset so a later switch to offset mode uses a supplied `--period`
or fresh samples. The plan and console show the resolved choices
per vendor. Review notes label payment dates and derived invoice dates and
periods. Payment dates remain in the note and exported input; `due_date` stays
unknown unless explicitly supplied. Overall amounts remain unchanged, while
cost reporting and coverage move to the derived invoice month. Repairing already
approved rows requires separate, audited review revisions.

## Disposable production probe

This invokes the same production checks as CI. The temporary data disappears when
the container exits; no installation configuration or real invoice data is used.

```sh
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /data:mode=1777 --tmpfs /tmp --mount type=bind,source="$(pwd)/docs/examples/parsers",target=/parsers,readonly --env HOUSE_BILLS_PARSER_PLUGINS=/parsers --env HOUSE_BILLS_SECRET_KEY=synthetic-container-check-key-never-for-runtime-000000000000000000 --env HOUSE_BILLS_ALLOWED_HOSTS=ci.invalid house-bills:local python -m tools.check_production
```

The probe requires an installed parser directory: a parsed synthetic upload is part of
what it verifies, and the image ships none.

Mount a secret file and set `HOUSE_BILLS_SECRET_KEY_FILE` instead of
`HOUSE_BILLS_SECRET_KEY` to probe that path. The recovery configuration inside the probe
records the effective settings either way.

The probe verifies parsed/manual upload and review, correction history, reporting, duplicates,
private source access, migration guards and static/HTTPS behavior. It also checks parser
directory path policy, load status, fingerprints, the host implementation digest the
corrections require and the read-only mount, that
`parsers --check` rejects a configured vendor format with no installed parser even for an
empty or missing directory, and that a single-file parser loads when mounted. The strict
`docker run` check and the Chromium job mount the same reviewed directory read-only,
because neither build context contains parser code. CI also copies
`docs/examples/parsers/` into an operator-owned directory and runs the probe through
`compose.parser-plugins.yaml`, so the override, effective non-root UID, read-only mount,
denied writes and storage-path rejection are exercised together. It creates
a checksum-verified backup, restores all database rows and originals into a new directory,
then starts that instance with migrations disabled and checks authenticated HTTP reports
and original downloads. This establishes local image behavior, not NAS deployment.

## Grafana verification

Build the development and browser images, then run the disposable integration:

```sh
python -m tools.check_api_grafana
```

The driver keeps disposable API tokens in memory and passes only their SHA-256 digests
to the API container; Grafana stores its reporting token in encrypted `secureJsonData`.
It starts [isolated Compose services](../compose.api-check.yaml), seeds 1,101 invented
approved invoices and checks Infinity backend totals, UTC endpoints, live
approvals/corrections, the sequential client example, synthetic responses and visible
bounds failures. It uses Grafana 13.2.4 and Infinity 4.1.6, then removes only that check
project's containers and volume.

`--overview <dashboard.json>` validates an external dashboard; an external driver can
pass an `extra_check` callback to `tools.check_api_grafana.main`.
`HOUSE_BILLS_CHECK_API_PORT` and `HOUSE_BILLS_CHECK_GRAFANA_PORT` override the default
local ports 8002 and 3002. Installation Grafana provisioning and consumer-specific
dashboards are separate work.

## Releases

The release workflow accepts stable numeric `X.Y.Z` tags on main commits with a successful
CI push run containing all three application, browser and container jobs. It builds the
versioned `linux/amd64` and `linux/arm64` images separately by digest, runs the production
probe on each platform, audits each one and emits one SPDX SBOM per platform. Only the
checked digests are joined into the published image index, which carries the provenance
attestation; each platform manifest carries its own SBOM attestation. Existing version
tags are not overwritten; `latest` advances only for the current stable release and points
at the attested index. Pushing the tag immediately after a
merge is fine: the workflow waits up to fifteen minutes for the CI run on that commit to
conclude instead of failing, and re-running it is always safe, because an existing image
version is never overwritten. A Git tag supplies the image version
and application footer through the `HOUSE_BILLS_VERSION` build argument; no version bump
in `pyproject.toml` or `uv.lock` is needed. See [application version and update checks](deployment.md#configure-and-initialize).

Because a merge made with `GITHUB_TOKEN` starts no push run, a commit merged that way can
never carry a release. `.github/workflows/dependabot-auto-merge.yml` therefore merges with the
`AUTOMERGE_TOKEN` Dependabot secret: a fine-grained token limited to this repository with
`contents: write` and `pull requests: write`, stored under Dependabot secrets because Actions
secrets are not visible to workflows that Dependabot triggers. Without it that job fails before
merging.

On a clean, committed `main` checkout, create a local annotated tag in PowerShell:

```powershell
./tools/tag_release.ps1 -Version 0.0.1 -WhatIf
./tools/tag_release.ps1 -Version 0.0.1
```

Use the chosen version; `0.0.1` is illustrative. After the first stable tag, omitting
`-Version` increments its patch component. The helper pushes only when explicitly
given `-Push`; publishing a tag triggers image/release publication. Obtain authorization
before pushing. CI and releases never deploy or upgrade a NAS instance.

The workflow ends by requiring the GHCR package to be pullable without authentication,
because GitHub creates container packages private even for a public repository. It asks
GitHub to set the visibility itself and otherwise fails with the one-time instruction to
open the package settings and make it public; later releases inherit it.

Use the [production probe](#disposable-production-probe) for a local build.
In Linux with Docker, `bash tools/audit_image.sh house-bills:local` audits that image;
an optional second argument selects the SPDX output path and a third scans one platform,
for example `linux/arm64`. The script verifies its pinned Trivy download before use.
`tools/check_release_image.sh` is what the release workflow runs per platform: it expects
`IMAGE`, `VERSION`, `SBOM` and `PLATFORM` in the environment, runs the production probe on
the pulled digest with the reviewed example parsers mounted read-only at `/parsers` and
then audits it. The optional `TIMEOUT_SCALE` multiplies the probe's startup, request and
subprocess budgets; the arm64 step sets it to 20 because QEMU's Python execution is about
an order of magnitude slower than the native builder, which made a fixed 20-second
startup budget fail during migrations.

The arm64 image is built under emulation and is first exercised in the release workflow;
no arm64 host is available for local verification.

## Dependency updates

Use uv 0.13.10 for lockfile/export tooling. It can run on the editing host without running
the Django application there. Edit the exact direct dependency pins in `pyproject.toml`,
then regenerate the lock:

```sh
uv lock
```

Rebuild the affected targets and run the relevant checks. Docker generates hash-pinned
requirement exports directly from `uv.lock`; exports are build artifacts, so Dependabot
updates need only change `pyproject.toml` and `uv.lock`. The Dockerfile owns Python's exact
patch pin, while `requires-python` controls the supported series for uv on the editing host.
The build records that interpreter version and the locked pdfplumber version for
`tools/check_runtime.py` to verify in every image target. Development dependencies
are installed without resolution into a virtualenv that shares the image's application
dependencies. Production excludes the test toolchain and removes pip.

For browser updates, change the exact Playwright pin in `package.json`, regenerate
`package-lock.json` with npm, rebuild the browser target and run its audit/scenario.
Keep the Node digest and major version in the Dockerfile aligned. Browser tooling does
not add an application frontend build or runtime JavaScript dependency.
