# Parser candidate contract

The framework-independent types in `bills/parsing/types.py` describe extraction
candidates. Installed layouts, versions and revisions are listed in
[deterministic parsing](parsing.md); that guide also covers routing and proposal
persistence.

Extraction attempts also record private routing metadata: matched parsers with their
family/version/revision, bounded plugin filename, source fingerprint and code fingerprint,
the selected parser, `API_VERSION`, the host `APP_VERSION`, a digest over the installed
directory, the host implementation digest, per-stage parser failures and parser-directory
load errors. A parser fingerprint is a SHA-256
over the exact compiled source snapshot that executed, including its declared
family/version/revision; bytecode caches are never read. Its code fingerprint covers that
snapshot plus the transitive sibling modules it imports, so changing a shared helper moves
the parser's identity even though its own file is unchanged. The host implementation
digest covers the parsing package and classification code that executes hooks. It is not
part of the immutable original, and re-parsing after a parser or shared-code change
legitimately yields new fingerprints on a new attempt.

`reader.read_pdf()` returns text lines with one-based page numbers and PDF-point
bounding boxes `(x0, top, x1, bottom)`. A four-point vertical tolerance keeps totals
together when labels and amounts have slightly different baselines. Reading does not
recognize vendors or assign properties. Call an installed parser explicitly:

```python
from bills.parsing import registry
from bills.parsing.reader import read_pdf

parser = registry.installed("layout_01", "v1")  # installed from the parser directory
candidate = parser.parse(read_pdf("private/example.pdf"))
private_result = candidate.to_dict()
```

Parser files contain no vendor identities beyond the printed labels they match. The
registry selects by structure and keeps earlier versions available for older invoices. Historical
`Avfall prodnr ... Kärl ...` headings identify their named waste fraction from each
section's printed net and VAT totals.

## Structure and precision

| Candidate value | Convention |
| --- | --- |
| Header | Invoice reference, invoice/due dates, SEK, net, VAT, rounding, invoice total and amount due, with field evidence. |
| Identifiers | Customer account is supporting evidence only. Each section retains its contract, product-number or installation keys; network sections also retain installation keys. Proposed property mapping is separate routing metadata. |
| Section | One service and contract/product/installation allocation, with optional waste cost `subcategory`, explicit signed net, VAT and gross totals, an overall billing period and period/tax/total evidence. Shared invoices retain multiple sections in one candidate. |
| Usage | Signed integer thousandths, unit, utility, a complete start and end period and basis: `measured`, `estimated`, `reversal`, `billed` or `billed_weight`. A missing period is a contract failure. |
| Evidence | Original extracted text, page and bounding box. Treat the complete serialized result as private. |
| Review | `requires_review=True` for every result, including financially reconciled results. `issues` contains consistency failures. |

Money and quantities follow the shared [storage convention](data-model.md#records-and-precision).
Parsing uses Decimal, rejects overprecision and never silently rounds an input. Rate and
meter-reading text can retain additional precision in evidence. Missing information stays
unknown, not zero.

Periods follow the [start-inclusive/end-exclusive storage convention](data-model.md#records-and-precision).
Layout 01 uses reading boundaries directly;
layout 02's printed inclusive final day becomes the following date. Invoice dates,
reading dates and service periods remain distinct. Layout 01 retains the printed overall
service billing period. Layout 02 derives the covering period from its printed consumption
periods, falling back to other dated billing rows when consumption is invalid or absent.
Usage retains its own intervals, including dated reversals within a longer settlement.
The allocation period does not imply that all fees cover the same days or that its cost
can be prorated evenly. Calendar-month proration remains a later reporting decision.

Water price rows yield billed usage with explicit reversals and estimated/measured
evidence. Waste usage comes from billed kg rows; container litres, collection counts and
individual weight events do not become additional usage. Network usage comes from its
dated billed readings, retaining consecutive intervals through the end of the billed
period. Their summed consumption is checked against repeated energy price quantities.
Missing, invalid or ambiguous reading periods produce consumption warnings even when
the costs reconcile. Supply price rows must agree for each period; their repeated
quantities produce one usage record. Annual
estimates, historical charts and cumulative readings are excluded. Network and supply
remain separate sources; [approved reporting](reporting.md#consumption-and-electricity-selection)
selects canonical consumption.

Each billed waste usage row retains `subcategory`: `restavfall` or `matavfall`,
inferred from that row's explicit label. Container headers and individual weight
events do not override the billed row's type or add to its quantity. Other utilities
store an empty usage subcategory; electricity's Elnät/Elhandel distinction comes from
its service. Shared waste fees remain in the printed contract total.

Waste cost sections can use `waste_collection` or `tank_emptying`, separately from
consumption subcategories. Layout 01 labels waste collection from explicit billed rows;
Layout 03 identifies them from explicit billed collection
or tank-emptying items. A mixed total retains its amounts and an unclassified cost
subcategory, with a warning to split the allocations during review. Earlier candidate
and approval JSON remains immutable and is adapted in memory from explicit evidence.

## Financial reconciliation

Printed service net and VAT are authoritative. Normally no per-fee VAT or gross is
calculated, and fee descriptions and amounts are optional. Layout 01 separates
explicitly priced waste fractions and Effektavgift from their combined charges,
apportioning VAT to the unchanged printed contract total; see
[parsing](parsing.md#configuration-and-versions). Costs are never derived from weights
or unit prices, and power is never converted into kWh. Missing or invalid charges leave
the combined allocation for review. Other price rows supply billed consumption/periods
or corroborate network readings; the original PDF and immutable page evidence retain the
source detail.

Net plus VAT must equal each service's cost including VAT. Service net and VAT must sum
to the header values; service costs plus explicit invoice rounding must equal the invoice
total. The combined printed waste subtotal is checked across its contract sections.
Invalid usage keeps independently extracted cost totals available for review.

The representative documents have no carried balance, so invoice total and amount due
coincide. An explicit invoice-total field is retained separately when present; a
difference needs review. Unsupported layouts require manual review. Missing or invalid
headers retain nulls, issues and independent candidate values. Section failures retain
previously extracted fields; ingestion preserves the original and readable page
evidence. Vendor recognition, structural matching, duplicate detection and immutable
attempt persistence are integrated. [Review forms](review.md) support manual correction
and explicit approval while preserving extraction evidence and earlier approved revisions.

Classification serialization includes each allocation's fixed `category` and
stable optional catalogue `subcategory` key. Installed parsers can continue to
produce legacy `service` keys; the adapter maps electricity network/supply to
Electricity and retains their explicit source distinction. Consumption has its
own catalogue selection within the allocation category. Older extraction and
review JSON is adapted in memory and remains immutable in storage. New catalogue
entries do not create new PDF extraction rules.
