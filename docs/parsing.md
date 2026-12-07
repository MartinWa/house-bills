# Deterministic parsing and review proposals

Every newly stored PDF is parsed synchronously by the shared ingestion service.
Reading, vendor recognition, layout matching, section extraction, property mapping
and reconciliation are separate operations. PDF work runs outside database write
transactions and creates private proposals. Approval remains explicit through
[review and correction forms](review.md).

Open **Documents** and select an upload to see its **Extracted proposal** summary:
vendor, reference, invoice date, total and review-issue count. **Review invoice** on
document detail shows the whole proposal as editable values: amounts, property/service
allocations, signed billed usage and review issues. Usage periods there show their final
billed day; stored periods are [start-inclusive/end-exclusive](data-model.md#records-and-precision).
Correct missing or uncertain fields, assign properties and approve validated records.
Unsupported sources have the same manual
entry path. The form requires acknowledgement of extraction warnings and validates
the replacement values before approval.

## Configuration and versions

Configure vendor identification, compatible invoice formats and invoice property rules
in Administration; see [configuration](data-model.md). Recognition uses labelled
organization/VAT cover fields and legal identity in a bounded F-skatt footer, including
wrapped cover footers above a payment slip. Recipient addresses, filenames, customer accounts and arbitrary numbers in
service specifications do not identify the vendor. Conflicting vendors need review.

The registry in `bills/parsing/registry.py` lists the installed parsers and their
implementation revisions. It is built lazily from the configured parser directory, so the
image itself ships no parser code; see [installing parsers](parser-authoring.md#installed-parsers). A recognized
vendor's compatible families limit structural matches. With an unknown vendor, an
unambiguous installed structure can still yield fields without vendor or property
assignments. Unknown or multiple matching versions remain review proposals. Dates and
filenames never select the newest parser. A family routes only after it is added to
a vendor's invoice formats; a recognized vendor with no formats yields **Invoice layout
is unsupported**. Matchers must be strict because exactly one match is required.

The repository ships reviewed example parsers in `docs/examples/parsers/` and installs none
of them. Copy the directory you need and install it read-only as described below. The
table lists what those examples cover; a revised example keeps its family/version and
increments its revision.

| Family/version | Billing structure | Revision |
| --- | --- | --- |
| `layout_01/v1` | Contract-based water, waste, network and supply; page continuations, explicit garden/fraction and demand costs, billed kW and dated water reversals. | `12` |
| `layout_01/v2` | Historical product-number water, network and supply, including printed `kbm` water units, explicit waste and demand costs and billed kW. | `7` |
| `layout_02/v1` | Electricity supply; installation details above each specification. | `3` |
| `layout_02/v2` | Replacement supply structure; service-specific title and inline installation key. | `2` |
| `layout_03/v1` | Quarterly waste or dated tank emptying; VAT basis and separate payment summary. | `3` |
| `layout_04/v1` | Electricity supply; cover totals and one installation specification. | `1` |
| `layout_05/v1` | Electricity supply; explicit consumption-period table beside a historical chart. | `2` |
| `layout_05/v2` | Electricity supply; printed billed consumption in a meter-reading table beside a chart. | `1` |
| `layout_06/v1` | Network and energy tax; repeated billed kWh quantities and inclusive VAT prices. | `4` |
| `layout_06/v2` | Network and energy tax; exclusive VAT prices or dated price changes with separate tax rows. | `3` |
| `layout_07/v1` | Electricity supply; area-labelled consumption and inclusive VAT totals. | `1` |
| `layout_08/v1` | Compact electricity supply summary with printed consumption, total, VAT and rounding. | `3` |

Support does not cover every historical invoice or future layout change. The examples are
the maintained reference implementations; a vendor format you need beyond them is your own
plugin. Spacing, case,
title punctuation and period dash changes preserve a version when its structural rules
still match. Normalization retains the original extracted text and coordinates as
evidence.

The v2 structures are selected by their product-number, meter-table or price-table
signatures; they coexist with v1 and do not route by invoice date. Legacy
network readings retain column order and exact grouped quantities. Network price rows
are checked against readings within their own printed periods. When a contract has no
overall period label, dated fee rows supply its cost period; billed waste weights keep
their separate collection intervals. Undated water reversals remain review issues.
Waste extraction keeps combined charges combined unless the mapped property has
enabled fraction cost services. For those services, Layout 01 splits explicit billed
fraction amounts into separate allocations, retaining shared fees under general
collection. VAT shares reconcile to the printed contract VAT. Missing charge amounts
keep the combined cost and require review. Supported contract/product blocks also
classify explicit garden costs and unambiguous named fraction blocks using their totals.
Annual collections, container volumes and collection counts are not kg usage.
A cost section needs no weight; reported zero kg is retained. Activating Plast,
Kartong or Glas only adds review choices. Their future layouts need explicit parser
support; activation does not divide existing combined costs or generate quantities.
Network and tax rate changes can use different dates; quantities reconcile between
boundaries shared by both tables. A printed price-effective date may precede its billed
period, but dates after the period and invalid dates require review. Dated price tables
select v2 even when the other table retains a plain inclusive VAT heading.

The compact supply parser handles missing word spaces only within its own structure.
It derives net cost by subtracting printed VAT and rounding from the specification total,
without calculating tax from fee rates. It retains one billed consumption and excludes
annual estimates and chart values. Unknown or conflicting footer identities remain
unresolved; legal footer matching requires its F-skatt anchor and nearby identifiers.
The cover payment amount remains separate from the specification total; a disagreement
requires review, and a missing specification total leaves costs unknown.
The specification total may be inline or in a nearby fragment to the right of its
label, including larger figures whose top coordinate differs from the label.

The added single-installation formats flag multiple identifiers/specifications for review.
Quarterly waste retains its service total and billing period without converting collections,
container litres or annual price quantities into weight consumption. Supply parsers
distinguish billed consumption from dated meter readings and charts; the chart format
requires its explicit consumption table. Monthly network combines network and energy-tax
costs while retaining repeated billed kWh once. Signed corrections and invalid quantity,
money and period fields remain covered by synthetic checks.

`layout_06` locally translates six checked Swedish character codes from its source font.
This translation is bounded to that parser and preserves untouched evidence. Unknown
codes in consumption require review; general encoding repair and OCR are not included.

Each section resolves its own installation, contract or product-number keys, then an
explicitly labelled delivery address, then the vendor's optional default property. Conflicts remain
unresolved. Network sections use local installation keys; document-wide fallback
requires exactly one distinct installation. Shared customer accounts never assign
all sections to one house. Proposed property IDs are snapshots; approval validates
current mappings or explicit reviewed assignments again.

## Proposals and failures

`ExtractionAttempt` stores layout/version/revision, candidate fields, all readable
page lines and private `routing` metadata: vendor, issuer evidence, layout matches with
source and code fingerprints, the selected parser, `API_VERSION`, host `APP_VERSION`, the
loaded installed-set digest, the host implementation digest, per-stage parser failures,
parser-directory load errors, invoice kind and proposed section properties. Missing values
are null. Independent
headers and previously extracted sections survive invalid fields or parser errors.
Parsers retain service cost totals and overall billing periods. Layout 01 waste-fraction
and Effektavgift VAT splits follow the [parser convention](#configuration-and-versions).
Remaining fee amounts are optional. Numeric precision, units, periods and
allocation/header reconciliation require validation. Repeated
supply price quantities yield one usage per period; network usage comes from its
dated billed readings. Multiple readings retain consecutive periods, and their total
must agree with the billed kWh. Incomplete or ambiguous readings are identified as
consumption warnings. Overlapping usage for the same property/source needs review.
See [parser authoring](parser-authoring.md) for the parser result contract and quantity
and tax conventions. `manage.py parser_try` and `manage.py parser_explain` test a parser
locally against a stored original without an upload or a restart; see
[the local loop](parser-authoring.md#the-local-loop).

Every attempt leaves the document in **Needs review**. Unknown or unreadable sources,
ambiguous routing and unexpected parser errors also record failed attempts with safe
reasons. The ambiguity message names the matching family/version entries. Malformed
parser results are rejected against a bounded candidate contract: independently valid
header fields and sections are retained, malformed portions are discarded with an issue,
and serialization is checked before the database write. Invalid extracted fields retain
candidate issues. Original bytes and checksums
are preserved. Parsing creates no approved allocations or usage; the approval service
rejects unresolved issues and invalid allocations. Recognized different-file invoice
identities become review records and expose source conflicts.

Damaged, textless, password-protected PDFs and PDFs exceeding 100 pages require
review. General OCR and encoding repair remain later work. Parsing runs synchronously
within the bounded upload; NAS timing has not been measured.

## Retry and selected re-parsing

Exact duplicates retain their existing attempt, including failures and approved edits.
A per-document process lock serializes initial parsing. Storage recovery and re-upload
resume initial processing when an interruption left no attempt. Database errors retain
the original for retry. Backups use the shared storage lock in
[backup and recovery](backup-and-recovery.md#recovery-and-backup-coordination).

After changing configuration or installing a parser update, explicitly re-parse
selected retained document IDs:

```sh
docker compose -f compose.development.yaml exec -T house-bills python manage.py parse_documents 12 19
```

For production use the production Compose service. Each document gets a new immutable
proposal, preserving approved allocations, review history and published originals.
The command requires existing IDs and recoverable original storage. The document page
also offers **Re-parse document**. Repeated submissions of that same re-parsing form
cannot append another attempt after its observed extraction revision changes.

For an approved invoice, **Proposed differences** compares headers, identifiers,
properties, services, allocation totals/periods and consumption with a newer extraction.
**Review invoice** starts with the retained approval; **Load latest extraction** inside
review starts with the separate proposal when it has changes awaiting review.
Only saving a valid correction accepts its values.
Both review and extraction revisions are checked when saving, so an older form cannot
replace newer work. Re-parsing a changed invoice identity preserves one current invoice
for the original and leaves approved values intact.


## Parser profiles in the browser

Parser code is installed by the operator, so the failure modes are invisible in the
browser: a missing directory makes every upload unsupported, one rejected file removes
its family from routing, and a vendor format whose parser was removed only fails the
deployment check. Three read-only views close that gap; none of them uploads, edits,
reloads or approves parser code.

**Document** and **Review invoice** show a small **Extraction source** block for the
latest attempt and for the approval-linked extraction respectively. It names the parser
family, version, revision and plugin file, the first eight characters of the source and
code fingerprints (the full value is the title), and the installed state: **Matches the
installed parser** or the first failing check. A format that is no longer installed, a
different revision, changed parser source, changed shared code or a changed host
implementation each end with **Re-parse to refresh this proposal**. Re-parsing is the
only way to refresh a recorded attempt; neither approve nor a correction is blocked.
Attempts that never routed show **No installed parser matched at extraction time** with
the parser-directory errors recorded at that moment. Attempts recorded before parser
identity existed show their family/version/revision and **Parser metadata was not
recorded; re-parse to record it**. Missing plugin filenames on older attempts are treated
the same way.

Documents, review and the parser page also show a **parser health** notice to every
signed-in user: rejected files with their bounded names and codes, a configured directory
with no parsers, or no configured directory at all. Load errors come first, then
emptiness, then configuration, because a failed discovery produces neither parsers nor
files. Recorded state says **at extraction time**; the notice describes the serving
worker **now**. The registry is a one-shot per-process cache, so changing files on disk
requires a restart of every worker before the notice or a re-parse sees them.

**Installed parsers** (`/parsers/`, staff only, linked from the User menu next to
Administration) lists every installed profile with its file, family/version/revision,
short fingerprints and shared-sibling count; the load errors; each vendor format with no
installed parser and a link to that vendor's admin page; and the host implementation and plugin-set
digests with `API_VERSION` and `APP_VERSION`; the plugin-set digest is the one an attempt
records, so a recorded attempt compares directly with the running worker. Removing the selection on the vendor page is
the cleanup action. The command line stays the deployment gate:
`manage.py parsers --check` fails on the same conditions, and the page repeats that
changing files requires a container restart and an explicit re-parse. A staff check
redirects non-staff to the admin sign-in.

The page also names the parser directory's state without its path: **tracked-example** for
`docs/examples/parsers`, where a parser written is committed and linted by CI, **operator
directory** for any configured override, and **unconfigured** when the setting is empty.
Below it the page states the gate itself: the host implementation digest is available, no
file was rejected and every configured vendor format has an installed parser. The gate is
read from the registry the worker already built, because `parsers --check` resets it and a
page must not change routing under a running upload.

**Document** also shows a staff-only **Recorded routing** disclosure beside **Extraction
source**. It reports what that attempt recorded, and only that: the set is bounded by the
invoice formats the application considered, so it never claims what another installed
parser would do with the file. It names the vendor the attempt recognized, states that a
recognized vendor's record has since been deleted, or states that **No vendor was
recognized at extraction time** and lists the identifiers that were found. Beside that
recorded outcome it shows what those identifiers map to today, matched by kind and value as
recognition matches them: the vendors that carry them, with the duplicate mapping to remove
when there are several, or the admin form to create one when there are none. It states the
format selected on the vendor against the formats considered: when a vendor was recognized and selects none, the panel says **No format
selected on this vendor, so no parser was run** and links to that vendor, which is the
trap that otherwise leaves an attempt with no matches and no reason. Every recorded match
is listed with its file and marked **Selected** or **Matched but not selected**, so the
ambiguous case is visible without a terminal. The matcher failures recorded on the attempt
are listed with the cause and fix for their code, and so are the parser-directory errors
recorded at that moment. The plugin-set and host-implementation prefixes are shown last, so
an attempt can be compared with `/parsers/`. Attempts recorded before routing was stored
show a re-parse note instead.

**Documents** adds a **Parser** column, a **Stale** filter link and **Re-parse selected**.
The column reports the recorded state of each row's latest attempt, read in one query for
the page: **Current**, **Stale**, **Not recorded**, **Not routed**, or an em dash for a
document with no attempt. **Stale** means the recorded parser is no longer the loaded one:
it is not installed, or its revision, source, shared code or host implementation changed.
Neither **Not recorded** nor **Not routed** is stale. The **Stale** link selects the same
set and deliberately clears the default **Needs attention** filter, because a parser change
invalidates approved and done documents that the default would hide; it is a link rather
than a filter field so that the default cannot travel with it. Selecting rows and
choosing **Re-parse selected** re-parses up to 25 documents in one submit, each with the
extraction revision the page rendered, and reports one outcome per row: a new extraction, an extraction
that recorded a read failure and needs attention, a review opened elsewhere since the page
loaded, a document deleted since the page loaded, or an original that is unavailable.
Manual entries are skipped. The write is the same action as **Re-parse document**, with the
same access policy, and it retains approved values and earlier attempts.

Writing and installing a parser file still needs file access: no page uploads, edits,
reloads or runs a parser file, so the browser is one restart behind the author's editor and
the commands above stay the fast path. The parser set is loaded lazily, by the first request
that needs it — the health notice, the documents list's parser column, `/parsers/` or an
upload — under the registry's build lock, so a cold worker pays for discovery once. No
request ever resets or replaces that set, which is why a file changed on disk still needs a
restart before any page or re-parse sees it.

The page never shows the parser directory, a filesystem path, exception text or invoice
values. Display helpers live in `bills/parser_profiles.py` and `bills/parser_health.py`,
outside `bills/parsing/`, because every source file there feeds the host implementation
digest that retained corrections verify. The profile codes are shared with correction
verification, but each caller owns its wording.

