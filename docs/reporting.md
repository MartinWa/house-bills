# Approved reporting

**Reports** has four sections behind one shared period and property toolbar: an overview
and separate costs, consumption and waste pages. Approval and correction appear on the
next request. Proposals, failed extraction attempts and earlier approval revisions do
not contribute to totals. Reports require login and are never cached. Invoices
transcribed without an original PDF contribute normally.

Each section counts only the invoices that contribute to that section. The overview
counts the invoices that carry the selected costs and splits them into PDF and manual
sources; the consumption page resolves the source of the invoices behind its totals,
selected consumption and review issues. A shared allocation never counts an invoice
twice inside one section. Section invoice sets are not unioned, so the overview count
can differ from the historical `read_report` union when an invoice's billed period
overlaps the filter while its invoice date does not.

Cost totals and the Consumption table display whole numbers, rounded after summing
exact stored units, with halves rounded away from zero. Waste weights and invoice
details retain the reported precision, as do invoice/review pages and SQL views.

Costs use invoice dates. Consumption filters include the complete billed intervals
that overlap the chosen dates; selecting one day inside a monthly interval includes
that whole interval. No quantity or cost is prorated. Electricity source selection
uses all approved records before applying the report filters, including network bills
with a different invoice date.

## Missing invoices

**Missing invoices** checks one combined bill per vendor and scheduled invoice
month, bounded by tracked regular services and dated service vendor assignments.
Several properties or services on a bill do not multiply the invoice count.
Property and category filters select relevant services while keeping each vendor
bill counted once. Effective schedule dates and the first expected invoice month
are separate; dated frequency changes retain earlier expectations.

Approved invoices and pending documents match by vendor and invoice date,
independently of their allocation and consumption periods. Credits cannot satisfy
a regular expectation. Pending documents remain **Needs review**, including
unresolved allocations. Approved receipt is visible separately from
**Incomplete allocations**. Expand a bill's required services to inspect each
property/category/subcategory match. Occasional tank emptying is not required on
every bill and cannot satisfy a regular waste-collection check.

Missing bills become **Missing** after the scheduled month plus its stored grace
days. **Not sent this month** records a vendor-wide reason once. Existing scoped
annotations remain visible on their services. A received bill takes precedence
over a no-invoice annotation. An absent allocation still needs review; after
review of the approved invoice, an explicit service confirmation can excuse it
for that revision. Corrections invalidate that review binding while retaining its
history; a stale confirmation cannot excuse a missing bill. A later matching
allocation takes precedence.

Reporting-only API credentials can read labelled expectations, an independent
content-review queue, and a combined attention table through
`/reports/missing-invoices`, `/reports/review-queue` and `/reports/attention`.
Combined rows count each human document decision once and attach its related
expectations. Coverage statistics still count bills, so these source statistics
must not be added together. Worker waits and storage-only maintenance are outside
the content-review queue. See the [reporting contract](api/reporting-contract.md).

For an invoice list with costs, use `/reports/invoice-costs`. Each row contains
the complete cost for that invoice under the selected filters, including all
matching allocations before invoice pagination. A property filter returns that
house's allocated share of a shared bill. The list includes approved invoices
and signed credits; unknown amounts remain null. It contains no allocation details.

Active regular services without vendors show **Needs vendor**. Assigned vendors
without applicable schedules show **Needs billing schedule**. Configuration links
lead to the appropriate editors. The service detail table also retains occasional,
ended and disabled activity and vendor history.

## Report sections

Each page title carries the property selector on its right, so the property is one choice
per page and the period presets are the only date control: a report has no date inputs.
The presets set `date_from`/`date_to`; with neither date a report covers every approved
fact. On costs the category is a pill row above the bars. Section links keep the period and
the property and drop the category: the waste page is always waste and the consumption page
is always billed usage.

Each page states one headline figure in a green box above its content: the period total
and average per month on the overview and the costs page, the total per utility and unit
on consumption, and the waste total on waste. The divider behind an average is not shown;
the number is the total divided by the billed months it covers.

Consumption and waste show one view at a time. Below the green box, a row of pills selects
the view: consumption offers totals, by source and billed power, and waste offers totals,
breakdown and invoice details. The pills are radio buttons: CSS `:has()` reveals the
selected panel, so the page needs no JavaScript, and a browser without `:has()` shows every
panel. The pills and the cost categories are a plain underlined tab strip, so the filled
section bar is the only segmented control on the page.

**Overview** shows the household total for the selected period and its average per month,
then one card per category comparing the focus year with the two earlier years. Each
card's note states the months the focus year covers, and the focus year row states its
difference against the year before it in currency, so the card does not repeat a divisor
under every year. The percentage comparison and its coverage caveats stay in the
[analytical API](api/analytics-contract.md); the page shows the difference itself. The
invoice counts and the missing-bill count are available from the invoice list and the
coverage page, not from this page.

**Costs** shows month-by-month bars for the three years, one table per category, each
captioned with its total for the selected period. The category pills narrow the page to
one category. The per-property rows and the effective unit cost block belong to the
[analytical API](api/analytics-contract.md) only; the page does not show them.

Every month row holds the three year bars side by side as one cluster, scaled against the
page peak, with the focus year's exact figure in its own column at the right. The other
two years' figures are in each bar's tooltip and in the API; printing all three under
every bar made the rows read as scattered numbers rather than a chart, and a month with no
bills for that year keeps a visible stub rather than a label.

**Consumption** leads with the same month bars, one table per utility and unit, then the
consumption totals, the source and basis breakdown, billed power and the electricity
review issues. **Waste** keeps the waste total, the per-property totals, the fraction
breakdown and the invoice details. The waste page is reachable by URL but is no longer one
of the section links.

**Comparison windows.** A window shorter than a year — a month, a season or a rolling
year — compares with the same span one and two years earlier, so last November is measured
against the two earlier Novembers. A whole calendar year or an undated request keeps the
calendar-year windows.

**Average per month.** Months are counted from billed periods, not from invoices. For a
category and window, the total is the sum of the gross amounts whose invoice date falls
in the window, and the divisor is the number of calendar months that any of those
allocations cover inside the window, taken from `period_start` and `period_end`. A
quarterly bill counts three months and an annual tank emptying counts twelve. A credit
carries the same billed period as the bill it corrects, so both map to the same months
and cannot double-count them. If any contributing gross amount is unknown, the total
and the average stay unknown rather than averaging only the known months. Categories
cover different months, so per-category averages do not add up to the household average;
each average states its own divisor.

**Partial periods.** The current year runs to the last billed day in scope, and both
baseline years are cut on the same day, so a comparison is like-for-like. When either
window's bill coverage is incomplete, the change is shown as unavailable with its
reason, using the same wording as the analytical API.

**Unit cost block.** The effective rate block is deliberately undated: it uses whole
billed periods, so a narrow date preset never turns it into an unavailable rate. Each
row states the periods it covers, one row per property, utility and waste fraction.
Combined or unrelated waste costs keep no per-kg rate, and no category-level rate is
computed. The full rule is in the
[analytics contract](api/analytics-contract.md#period-aligned-effective-unit-costs).

## SQL views

The application database exposes read-only reporting views using native SQLite
functions, accessible through an ordinary SQLite connection without an export refresh.
Cost and usage rows carry `category` and `subcategory`: electricity uses
`electricity_network` (Elnät) and `electricity_supply` (Elhandel); waste costs use
`waste_collection` and `tank_emptying`, with unclassified costs left empty; waste usage
uses `restavfall`, `matavfall` or an empty, unspecified subcategory. Other categories
retain their service keys without a subcategory.

The Reports screen groups waste consumption by subcategory. Electricity consumption
keeps one combined total using the existing source preference; its source breakdown
shows Elnät and Elhandel. Group raw waste queries by `subcategory` when comparing types.

| View | One row represents |
| --- | --- |
| `reporting_invoices` | One currently approved invoice header. |
| `reporting_costs` | One approved property/service allocation, including its billing period. |
| `reporting_usage` | One signed billed consumption interval, retaining every source and basis. |
| `reporting_electricity_selection` | One raw electricity interval with its selection and reason. |
| `reporting_electricity_usage` | One electricity interval selected for combined consumption reporting. |
| `reporting_waste_costs` | One approved waste cost, with catalogue fraction kind and label. |
| `reporting_waste_usage` | One invoice-reported waste weight, with its own classification and basis. |
| `reporting_invoice_coverage` | One shared vendor/month invoice expectation, or an unassigned service, with receipt counts and status. |

The views contain invoice/document IDs, references, vendor IDs/names/slugs, invoice
kind/date, review revision and approval time. Cost and usage rows also identify the
property by ID/name/slug and the allocation by `allocation_id`/`section_key`. They
exclude issuer/installation identifiers, source paths, extracted text, review
snapshots and user account details. The application database still contains private
configuration and login tables; these views do not create an external access boundary.

`reporting_invoice_coverage` exposes one combined vendor/month expectation with
schedule policy, required/received service counts, optional cost counts, approved/pending receipt counts,
representative invoice/document IDs and status. `reporting_service_coverage`
provides the property, category, subcategory and assignment detail behind each
bill, including service group, effective cost-pattern ID, `cost_required` and
retained scoped annotations. Optional absent costs have status `not_due`.
Unassigned rows retain their service
ID; unscheduled assignments remain visible. Native views include months through
the current UTC month and use UTC status dates. The application can also inspect
explicit future month ranges without changing configured records.

Pending waste sections derive labels only from explicit retained evidence. Existing
values, including an explicit empty subcategory, take precedence; immutable proposals
and approval snapshots are interpreted in memory without rewriting their JSON. The
[SQL examples](reporting-examples.sql) include combined-bill counts and service details
for Grafana-style tables.

Invoice IDs persist through correction. Allocation and usage IDs change when the
review service replaces the current normalized rows. Query the current views afresh;
do not append their rows to a historical total using those changing IDs.

### Money and dates

- Money remains exact signed integer minor units: `net_minor`, `vat_minor` and
  `gross_minor` on costs, with `currency`. Sum integers first and divide by `100.0`
  only for presentation. Costs never join consumption, so multiple intervals cannot
  multiply an allocation's amount.
- `reporting_invoices` retains `rounding_minor`, `invoice_total_minor` and
  `amount_due_minor` once per invoice. Rounding is not assigned to a property/service;
  shared invoices still have one header. Amount due may include another balance.
- `invoice_date` determines cost reporting. Cost rows retain their allocation's
  `period_start` and `period_end` independently of consumption periods.
- `invoice_time`, `period_start_time`, `period_end_time` and `approved_time` are
  integer Unix seconds. Date-only timestamps represent UTC midnight on that date;
  they are billing-date markers. `approved_time` represents the actual UTC approval.
- Periods are [start-inclusive and end-exclusive](data-model.md#records-and-precision).
  Screens display the inclusive last billed day. Consumption time series should retain
  both endpoints; a start marker does not turn a billed interval into an
  instantaneous measurement.

### Waste costs and reported weights

Reports show total approved waste cost and each property's total. The breakdown
contains separately billed fraction costs, general/combined/unspecified costs and
tank emptying. Every cost contributes once; the breakdown is already included in
the total. Tank emptying is part of the waste total and remains a separate line.
Unspecified and unfamiliar catalogue keys remain visible. Disabled historical
fractions continue to appear when referenced by approved facts.

Costs and weights are independent. A combined 200 SEK charge with Matavfall 12 kg
and Restavfall 8 kg stays combined. A separate 50 SEK garden charge increases the
waste total to 250 SEK without generating a weight. Fraction cost is `null` when
not separately reported; absent weights are `[]`. Printed zero costs and zero
weights remain zero. Quantities retain their signed values and bases; different
bases are displayed separately. Configured active fractions can show “Not reported”.

When enabled fraction cost services split explicit Layout 01 charges, each fraction
has its own net, VAT and gross cost while shared fees stay general; see
[parsing](parsing.md#configuration-and-versions). Every cost still contributes once, so
the overall waste total is preserved.

The Waste table's weights come from the same cost sections/invoices selected by
**invoice date**, including their independent billed periods. The existing
Consumption table continues to use **usage-period overlap**. Neither prorates
quantities. Monetary subcategory filters select costs; selecting Matavfall cost
does not split a combined waste cost or select its attached Matavfall weight.

Waste invoice details show the latest 50 matching cost records, their source
invoice, exact costs, independent weights and periods. Aggregate totals use all
matching records. API cost source pages also include attached `weights` with
invoice, section/usage, property, vendor, currency and period identifiers.

Service cost patterns affect completeness checks only. Missing weights never make
an invoice incomplete. An optional cost is accepted and reported when present;
a printed zero-cost section satisfies an expected cost. A fraction weight on a
combined section cannot satisfy a missing separately billed fraction cost. The
vendor's bill remains expected when all costs on a particular month are optional.

### Consumption and electricity selection

`reporting_usage` provides `utility`, `unit`, signed integer `quantity_milli`,
`source_service`, `basis`, its independent period and `source_page`. Sum integer
quantities before dividing by `1000.0`; keep electricity/kWh, water/m3 and waste/kg
separate. Basis retains `measured`, `estimated`, `billed`, `billed_weight` and `reversal`.
An allocation without consumption contributes costs without inventing zero usage.

Effektavgift costs use the Electricity subcategory `electricity_demand`. They are
removed from the Elnät allocation, so all electricity costs still sum to the original
invoice totals. `reporting_electricity_demand` exposes the billed power rows in kW,
stored in thousandths with their independent periods. Reports summarizes each property's
billed power with the arithmetic mean, highest and lowest recorded values. Each billed
value has equal weight; the mean is rounded to 0.001 kW. Only recorded values contribute,
and date filters select whole billed periods by overlap, independently of invoice dates.
Full calendar-month extrema show the month and year; other periods retain their exact
dates. Ties show the latest period and the number of other tied periods. Original rows
and invoice/source links are retained in collapsed invoice details.

An exact signed credit cancels one positive value with the same property, vendor,
period and magnitude, taking older invoice dates/IDs first. Reversed values are excluded
from the statistics. Unmatched negative values stay in the invoice details and are
counted as exclusions beside the affected property. Explicit zero values still contribute.
kW is not additive consumption and is excluded from electricity source selection,
kWh totals and consumption warnings.

To separate printed Effektavgift demand charges on already approved Layout 01
invoices, and for the `split_electricity_demand` / `split_waste_costs` commands, see
[re-parsing and stale forms](review.md#re-parsing-and-stale-forms).

Use raw usage for water and waste. Use `reporting_electricity_usage` for combined
electricity consumption; summing raw supply and network readings would count the
same consumption twice. Both electricity services still contribute to costs.

| `source_selection` | Meaning |
| --- | --- |
| `network` | Selected network consumption. |
| `supply_fallback` | Selected supply consumption whose whole period is disjoint from network intervals. |
| `network_preferred` | Supply interval fully covered by network intervals; excluded from combined consumption. |
| `needs_review` | Unspecified electricity source, ambiguous source overlap or partial network coverage; excluded and shown on Reports. |

Network coverage may be one interval or several consecutive readings. Gaps are checked;
matching the outer endpoints alone does not establish coverage. If network readings
cover only part of a supply interval, Reports retains the usable network readings and
shows the excluded supply interval for review. It does not infer the uncovered quantity.

Overlapping, uncancelled positive readings for the same property and source service
require review, including across invoices, vendors or different measurement bases.
Affected signed rows are excluded together; conflicting network rows also prevent an
overlapping supply fallback. Correct the affected invoices or remove duplicate
consumption through their review forms. Other costs and unambiguous intervals remain
available.

Exact signed corrections are retained. For overlap detection only, an equal negative
quantity cancels one positive with the same property, vendor, source service and exact
period, pairing older positive invoice dates/IDs first. Outside that electricity view,
the analytics coverage pairing also requires the same unit and sub-category, so a credit
for one waste fraction never cancels another fraction's weight. Each negative can cancel
at most one positive. The original, negative and replacement rows all remain in the
selected series, so their integer sum is the corrected quantity. An unmatched negative
remains a signed credit; a partial reversal does not silently resolve overlapping
positive periods. No invoice history or source evidence is rewritten by reporting.

## Queries and read consistency

[reporting-examples.sql](reporting-examples.sql) contains executable examples for
invoice-month costs, combined electricity costs, water/waste intervals, canonical
electricity, excluded intervals and invoice reconciliation. The reconciliation query
aggregates allocations before joining headers, avoiding repeated invoice totals and
rounding. Add property/date conditions to the final queries, after source selection.
Check `needs_review` rows alongside consumption totals to see exclusions.

The Reports page opens the existing application database with SQLite `mode=ro` and
`query_only=ON`, then uses a DEFERRED read transaction for one consistent snapshot.
Normal IMMEDIATE approval writes can proceed in WAL mode while the report keeps its
previous complete snapshot. The next request sees the committed revision. The
application creates no separate reporting database and needs no refresh status.

The canonical electricity selection is cached in-process, because evaluating it costs
about two seconds on real data. One read-only marker query over invoices, usage,
billing sections, properties, vendors and subcategories compares counts, the latest
approval time, the review-revision sum, quantity and amount sums and the label names,
so any approval, correction, rename or deletion moves it. An entry is keyed by the
resolved database path and the property ids, bounded like every other fact read, and at
most eight entries are kept. Cached rows are copied on read, so labels are never written
into them, and a lock guards the mapping against the two server threads. Cost
allocations, coverage, unit costs, waste and the response itself are never cached.

[Manual invoices without an original](review.md#manual-invoices-without-an-original)
are included in costs and in the source counts;
the application determines them from `bills_document.source` while rendering, not from
a reporting-view column. Synthetic checks cover exact totals, multiple readings, shared
invoices, source fallbacks, gaps/overlaps, signed reversals and replacements, duplicate
files, corrections/rollback, reversible migration, manual entries and read consistency
during writes.
The Chromium suite checks the authenticated report workflow and mobile layout;
the production probe verifies the same reports through Waitress.

Grafana reads the [reporting HTTP API](api.md) with a Reporting-only bearer token.
Dashboard configuration and provisioning are managed by the API consumer.
The [analytical contract](api/analytics-contract.md) describes their calendar
groups, whole billed intervals, complete power statistics, coverage, qualified
comparisons and period-aligned effective unit costs. Application checks exercise
the pinned Grafana/Infinity transport with synthetic data and UTC date boundaries.
