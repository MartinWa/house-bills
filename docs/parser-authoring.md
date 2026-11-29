# Parser authoring

This guide covers writing, installing and maintaining invoice parsers: the loader, the
stable parser API, fingerprints and the configuration hook. For how parsing fits into
upload, routing and review, see [deterministic parsing](parsing.md); for the candidate data
contract see [parser results](parser-results.md). Reviewed example parsers live in
[`docs/examples/parsers/`](examples/parsers/README.md).

## Maintenance

Keep earlier versions installed when adding a replacement. Increment the implementation
revision for bug fixes and add wholly synthetic regressions. Tests cover cosmetic,
replacement, unsupported and older layouts, partial failures, shared sections, units,
usage, property conflicts, recovery and preserved approvals. The production probe
uploads a synthetic bill through Waitress without development test dependencies.
Real PDFs, expected values and extraction evidence remain private.

Modules declare `FAMILY`, `VERSION` and `REVISION`, implement structural
`matches(pages)` and return a `Candidate` from `parse(pages, *, candidate=None)`.
An optional `read_header(pages)` extracts format-specific header fields before section
parsing so those fields survive a later parser failure. Use the existing candidate,
section, identifier, usage and evidence types; see [the result contract](parser-results.md).
To author a format, copy the closest example from `docs/examples/parsers/` into your own
parser directory, install it and explicitly re-parse selected documents. Follow
[contributing](../CONTRIBUTING.md) for fixtures/checks; a change to a shipped example is a
change to which the tests hold it.

## Installed parsers

All parser code is installed by the operator. The image contains none, so a new layout or
a private vendor format never requires an image rebuild or a source change to this
repository. A parser is a top-level `.py` file in an operator-managed directory mounted
read-only as `/parsers`. Set `HOUSE_BILLS_PARSER_PLUGINS=/parsers` (or
`HOUSE_BILLS_PARSER_PLUGINS_FILE` for a secret file) and add
`compose.parser-plugins.yaml`. The setting is empty by default, and an installation with
no parser directory stores uploads as unsupported review proposals. The directory is not
part of backups: redeploy it together with the image. Adding, changing or removing a
parser requires a container restart and an explicit re-parse of the affected documents:

```sh
cp docs/examples/parsers/*.py /opt/house-bills/parsers/  # reviewed examples only
python manage.py parsers --check
python manage.py parse_documents 12 19
```

Install the parser directory before configuring a vendor's invoice formats: the format
choices come from the installed set, so an empty registry offers no choice and a
configured family with no installed parser fails `parsers --check`. A selection whose
parser is no longer installed stays listed with no versions and can still be unselected,
so removing code does not require the admin.

The loader reads only top-level files whose names are Python identifiers. It accepts
regular files only (no symlinks, subpackages, FIFOs or devices), at most 64 files and
1 MiB per source. It adds no `sys.path` entry: shared code comes from `bills.parsing.api`
or from a sibling file in the same directory (see below). A bare `import helper` binds an
installed module or fails. It reads each source once, compiles that
snapshot and executes it in a private `house_bills_plugins.<stem>` module. Import must be
cheap and side-effect free: do not query the database, touch storage or write files,
because discovery also runs for management commands such as `migrate`.

Vocabulary is closed: services must be `electricity`,
`electricity_network`, `electricity_supply`, `water`, `waste` or `other`, and usage units
`kWh`, `kW`, `m3` or `kg`. District heating, gas and new units are later work; an
unsupported value fails validation rather than being silently accepted. The shipped
examples and the recognition helpers match Swedish labels, organisation/VAT identifiers
and the F-skatt footer anchor; those anchors are hard-coded, so installing a plugin is
not language or country support. Multi-country and multi-language recognition remains
later work and needs its own reviewed code.

### Shared code

Every `.py` file is loaded through the same bounded reader, so files may share code with
relative imports. A file whose name starts with `_` is a support module: it needs no
layout metadata, cannot be selected as a parser, and still contributes to the installed
set digest.

```python
# _supply.py
from bills.parsing import api


def extract_supply(candidate, pages): ...

# layout_02.py
from bills.parsing import api

from ._supply import extract_supply
```

Use a sibling import only inside the installed directory. Importing `bills.parsing`
internals directly bypasses the stable API: it works today and breaks silently when the
host changes. The shipped examples demonstrate both patterns.

### Stable API

Parsers import only `bills.parsing.api`, which re-exports the candidate types
(`Candidate`, `Section`, `Usage`, `Identifier`, `Evidence`), normalization helpers
(`NUMBER`, `DATE`, `PERIOD`, `money`, `quantity`, `source_date`, `source_period`, `unit`,
`anchor`, `starts`, `text`, `normalized_text`), extraction helpers (`header`,
`reconcile`, `find`, `AMOUNT`, `QUANTITY`, `capture`, `empty_header`, `installation`,
`identity_fields`, `cost_period`, `due_amount`, `price_quantities`, `tax_basis`,
`last_money`, `valid_number`), the classification lookups `waste_subcategory` and
`waste_cost_subcategory`, and the host-invoked split operations `split_waste_costs` and
`split_electricity_demand`. `API_VERSION = 1` keeps
those names, signatures and value conventions stable; breaking changes require a new
version. Everything else under `bills.parsing` is internal.

Amounts read through `last_money` and `header` reject a match that starts inside a digit
run, and reject a preceding run of digits that would overfill a group, so the tail of a
mis-grouped number is never read as a value of its own. Three-digit groups, neighbouring
counts, ungrouped amounts, signed amounts, identifiers, dates and month names stay valid. `valid_number`
exposes that check to a parser that iterates `AMOUNT` itself; its optional third argument
is the matched amount, for patterns whose match starts at a label. `last_money` raises
`Missing monetary amount` when a line carries no amount and `Invalid monetary amount`
when its final amount is such a tail, instead of falling back to an earlier match on the
line.

A module declares the version it targets and the loader rejects a mismatch before the
module reaches the registry:

```python
API_VERSION = 1
FAMILY = "private_energy"
VERSION = "v1"
REVISION = "1"
```

`FAMILY` uses `[a-z][a-z0-9_]*`, and `VERSION` and `REVISION` use
`[A-Za-z0-9][A-Za-z0-9._+-]*` within the model length limits. A `(FAMILY, VERSION)` pair
may not collide with another installed parser. Entry points are validated by
signature:

- `matches(pages)` returns a real `bool`. Raise or return a non-boolean and the parser is
excluded and its failure recorded; other parsers keep working.
- `read_header(pages)` returns a `Candidate`; `parse(pages, *, candidate=None)` mutates
  and returns the supplied candidate. The host checks both the return value, its identity
  with the supplied object and the candidate's parser metadata.
- `configure_sections` is optional; see [the configuration hook](#configuration-hook).

A candidate may be partial: null fields and financial inconsistencies are review issues,
not contract failures. Malformed objects, duplicate section IDs, too many sections/usages
and unsupported units are contract failures; the host then retains a safe review proposal
built from independently valid header fields and sections.

### Worked example

This wholly synthetic plugin uses only the public API and the standard library. It
matches one labelled structure, keeps a partial candidate when the amount is missing and
exposes an optional scoped configuration hook:

```python
"""Synthetic example: one water allocation per labelled invoice."""

import re

from bills.parsing import api

API_VERSION = 1
FAMILY = "example_water"
VERSION = "v1"
REVISION = "1"
LINE = re.compile(rf"Water charge\s+({api.DATE})\s+-\s+({api.DATE})\s+({api.NUMBER})\s+m3")


def matches(pages):
    return any("Example Utility invoice" in api.text(line) for page in pages for line in page)


def read_header(pages):
    return api.header(pages, FAMILY, VERSION, REVISION)


def parse(pages, *, candidate=None):
    candidate = candidate or read_header(pages)
    for line in (row for page in pages for row in page):
        match = LINE.search(api.text(line))
        if not match:
            continue
        start, end = api.source_date(match[1]), api.source_date(match[2])
        candidate.sections.append(
            api.Section(
                "section_01",
                "water",
                [],
                usages=[
                    api.Usage("water", "m3", api.quantity(match[3]), start, end, "billed", line)
                ],
                start=start,
                end=end,
                net_minor=candidate.net_minor,
                vat_minor=candidate.vat_minor,
                gross_minor=(candidate.net_minor or 0) + (candidate.vat_minor or 0),
            )
        )
    return api.reconcile(candidate)


def configure_sections(
    candidate, pages, section_properties, *, operation, section_ids, configuration
):
    # Operations in API version 1 are waste_cost_split and electricity_demand_split.
    return dict(section_properties), []
```

The shipped examples in `docs/examples/parsers/` follow the same shape at real size: each
declares its metadata, imports `bills.parsing.api`, and the v2 files reuse their v1
sibling with `from . import layout_01`. Read one before writing your own.

Test it against wholly synthetic PDFs with plain pages, without models or a database:

```python
from bills.parsing.plugins import discover
from bills.parsing.reader import read_pdf

pages = read_pdf("synthetic-example.pdf")
parser = discover("/parsers").parsers[0]
assert parser.matches(pages)
candidate = parser.parse(pages)
assert candidate.requires_review
print(candidate.to_dict())
```

Then place the file in the mounted directory and verify the load:

```sh
# Host directory is owned by the operator, readable but not writable by PUID.
docker compose -f compose.yaml -f compose.parser-plugins.yaml run --rm house-bills \
  python manage.py parsers --check
```

`parsers` lists every installed parser with its file, family/version/revision and
fingerprint, prints the host implementation digest, plus load errors. `--check` exits
non-zero for directory load errors, rejected files, a configured vendor format with no
installed parser or an unreadable host implementation digest, because retained corrections
cannot verify their host code without it. An unset or empty directory
passes when no vendor references an unavailable family, and stores uploads as manual
review work. A missing or unreadable configured directory leaves startup running with no
parsers and reports the load error; it does not raise a settings exception. Invalid path
policy is different: a relative production path or a path equal to or beneath `DATA_DIR` or
`MEDIA_ROOT` (including symlink aliases) rejects configuration.

### Fingerprints and failure isolation

Each accepted file has a SHA-256 fingerprint over the exact compiled source snapshot plus
its declared family/version/revision. Existing bytecode caches are neither read nor
written, so the fingerprint describes what executed. Support modules are digested too, so
a shared helper cannot change without moving the installed-set digest. Each module also
gets a code fingerprint over its own snapshot and the transitive sibling imports it
declares, so a parser that reuses shared code cannot keep its identity when that code
changes. Relative imports may appear in any filename order: the loader retries files that
wait on a sibling and reports only the files that never resolve.

The extraction attempt's `routing` payload records each matched parser's identity, plugin
filename, source and code fingerprints, the selected parser, host `APP_VERSION`,
`API_VERSION`, a digest over the installed directory and a digest over the host parsing
implementation, plus the parser-directory load errors that explain a missing parser. The
installed-directory digest covers every readable file through its identity or source
snapshot and adds the directory
and load error codes, so two different directories never share it. A retained
correction requires the recorded source fingerprint, code fingerprint and host
implementation digest, so changed parser code, shared code or hook implementation needs a
re-parse and review first. Re-parsing after such a change legitimately produces new
fingerprints on a
new attempt; earlier attempts stay immutable.

Entry-point exceptions and malformed results never break ingestion for other documents.
Diagnostics record a parser identity and stage, not exception text, paths, source snippets
or local values. Detailed failures are investigated locally with synthetic documents.
A failing matcher is excluded; a failing selected parser keeps a safe partial proposal;
a failing configuration hook restores the pre-hook candidate and property mapping.
Process exits, hangs and resource exhaustion are outside these guards.


## Configuration hook

`configure_sections(candidate, pages, section_properties, *, operation, section_ids,
configuration)` is an optional protocol, not an exported function. The host resolves the
exact recorded family/version through `api.configure(...)` and validates the effects in
both ingestion and retained corrections. API version 1 operations are `waste_cost_split`
and `electricity_demand_split`; each invocation requests exactly one. `section_ids` is a
frozen set of host-selected original IDs. `configuration` maps those IDs to plain records
with `enabled_waste_fractions` (a frozen set of catalogue keys) and is empty for demand
splitting. Hooks receive no Django objects and perform no database or storage access.
They may change only the requested cost/usage split in selected sections of that
operation's own service: waste splitting touches only waste allocations and demand
splitting only network allocations. Every other selected allocation, all unselected
sections, existing property assignments, headers, totals and unrelated usage must stay
intact. A new section must keep the printed identifiers of one selected source
allocation, inherit that source's property and stay within the source's own cost totals
and existing usage; identifier keys are the printed contract, product or installation
numbers. A complete fraction split may replace its parent allocation with the fraction
sections when it conserves the parent's costs and usage. Hooks return
`(section_properties, warnings)`, and the returned property mapping covers exactly the
resulting section IDs.
Unsupported operations return the values unchanged with an explicit warning. See
[review and correction](review.md#re-parsing-and-stale-forms) for how retained
corrections use the approval's exact recorded parser.

Parsers execute with application privileges. Read
[security expectations](../SECURITY.md) before mounting code; [NOTICE](../NOTICE)
states the licensing position for independently authored parsers. Distributable plugin
packaging — metadata, signing and trust on upgrade — is undecided later work; today an
install is a reviewed directory mounted read-only.

## The two scenarios

Both scenarios start with a PDF and end with a reviewed proposal. The
commands run in a shell inside the application container; `<id>` is a document ID and
`<file>` a file name inside the configured parser directory. The two diagnostic commands
write nothing: no attempt row and no document state, so a diagnostic run can neither replace
nor invalidate a proposal already recorded.

### A new vendor's first invoice

| # | Step | Command or place |
| --- | --- | --- |
| 1 | Upload the PDF as usual; it lands in **Needs review** with an unsupported-layout or unknown-vendor reason. | upload form |
| 2 | Read what that attempt recorded: **Extraction source** and **Recorded routing** on the document page (unknown vendor with the identifiers found, formats considered against formats selected), and the installed set with its load errors. | document page, `/parsers/` |
| 3 | Set `HOUSE_BILLS_DEV_PARSER_PLUGINS` to an ignored authoring directory, copy the closest example there, rename the module and reset `FAMILY`, `VERSION` and `REVISION`. | `docs/examples/parsers/` into `private/parsers/` |
| 4 | Read the evidence. The command rereads the PDF and prints its lines with page, box and text, up to `--max-lines` (200 by default); for staff, the **Stored page evidence** disclosure on the document page shows the first 100 lines as the latest attempt recorded them, which may predate the file under test. | `python manage.py parser_try --document <id> --lines` |
| 5 | Fill in `matches` and `parse`, re-running after each edit to read the recorded attempt, matches, routing, candidate and issues. | `python manage.py parser_try --document <id>` |
| 6 | Publish for the serving worker, then confirm the load. | restart the service, `python manage.py parsers --check` |
| 7 | Create the vendor, enter its organization and VAT identifiers **normalized** (`5560000000`, `SE556000000001`) and tick the new invoice format. The panel's **Create the vendor** and **Select the invoice format** links open the admin form directly. | Administration, **Vendor identification** and the vendor form |
| 8 | Prove the routing the application will now use: exactly one match, marked routed, with the vendor's format as the selected family. | `python manage.py parser_try --document <id>` |
| 9 | Re-parse and review; the proposal now names the parser in **Extraction source**. | `python manage.py parse_documents <id>` |

Steps 4 and 5 deliberately run **before** the vendor exists. A recognized vendor with no
format selected routes nothing, so creating the vendor first would leave step 5 with no
parser to inspect; with no vendor recognized, every installed family is considered and the
fallback runs the new `parse()`, which is what makes the candidate readable. Step 8 then
proves the routing the application will actually use, and a run there is the one that has to
name exactly one routed match.

### The vendor changes the structure

| # | Step | Command |
| --- | --- | --- |
| 1 | Run the *unchanged* directory against the new PDF: does the old parser still match, giving a silently wrong proposal, or nothing at all? | `python manage.py parser_try --document <new id>` |
| 2 | Compare old and new in the same run. | `python manage.py parser_try --document <old id> --document <new id>` |
| 3 | Decide: a new printed structure is a new `VERSION`; the same structure read wrongly is a new `REVISION`. | see [family, version and revision](#family-version-and-revision) |
| 4 | Add the new file, keeping the old one installed. | copy the closest sibling into the authoring directory |
| 5 | Prove that exactly one parser matches and routes each PDF. | `python manage.py parser_try --document <old id> --document <new id>` |
| 6 | Restart and gate. | restart the service, `python manage.py parsers --check` |
| 7 | Re-parse only the documents the change affects, then review. | `python manage.py parse_documents <ids>` |

A `docker compose run --rm` process builds a fresh registry each time, so a copied or
edited file is visible in the next `parser_try` without any restart; only the
long-running worker needs the restart in step 6 of scenario A and step 6 of scenario B. A
revision bump and a new sibling version both need a re-parse before review: the recorded
attempt describes the code that produced it, and a retained correction is refused until
the document is re-parsed and reviewed again (see
[re-parsing and stale forms](review.md#re-parsing-and-stale-forms)).

`parser_try` exits non-zero unless every source it was given was uniquely routed and
parsed, which is what makes step 5 of scenario B a proof rather than a printout: two
matching parsers, a vendor with no format selected or a failing entry point each fail the
run. A candidate that only needs review still counts as parsed, and an unknown vendor
counts as routed because ingestion falls back to every installed family and parses it.
`parser_explain` exits non-zero when the file it was given is rejected, the way
`parsers --check` fails the same directory, and zero when the file loads.

## Family, version and revision

`FAMILY` names one printed invoice format from one vendor, `VERSION` names one printed
structure within that format, and `REVISION` names one implementation of that structure.
The three are independent strings, validated by the loader, and a `(FAMILY, VERSION)` pair
may not collide with another installed parser.

Add a sibling version when the structure on the page changes: different labels, another
section, a rearranged totals row, a differently placed identifier. The new file declares
the same `FAMILY` with its own `VERSION`, and the old file stays exactly as it is. Bump the
revision when the structure is the same and the parser read it wrongly: a matcher that is
too narrow, an anchor the vendor moved one line, an amount read from the wrong row. A
revision bump edits the file that owns that version; a structure change never does,
because a parser whose matcher accepts both structures cannot tell them apart, and exactly
one match is what routes a document.

Earlier versions stay installed because every attempt records the parser that produced it:
family, version, revision, source fingerprint, the code fingerprint over its sibling
imports, and the host implementation digest. A retained correction runs only when the
recorded version is installed with that revision and those fingerprints, so deleting a
version refuses the corrections for the documents it parsed, reported as **This invoice
format is not installed**, and a selection whose parser is no longer installed stays listed
with no versions.

Editing v1 in place to read v2 output is therefore not an option. It moves v1's source
fingerprint and, if the revision changes, the identity every recorded v1 attempt carries,
so each of those attempts reports **A different parser revision is installed** or **The
parser source changed** and needs a re-parse and a fresh review before it can be corrected
again. The alternative, one file that matches both structures, breaks the routing rule
instead: two printed layouts would share one parse body and one set of recorded values.

Vendor format selection is family-only. `VendorLayoutFamily` stores a vendor and a
`family` (`bills/models.py`) and nothing else, so a new sibling version or a revision bump
needs no vendor edit at all: the family the vendor already selected keeps offering every
installed version in it. Only the first parser of a new family needs its format ticked.

## The local loop

One iteration of the loop, in order, from an example file to a reviewed proposal:

1. **Copy** the closest example into the authoring directory and rename the module, so the
   tracked examples stay untouched:

   ```sh
   cp docs/examples/parsers/layout_02.py private/parsers/vendor_energy.py
   ```

2. **Inspect** the load alone, before any document is involved:

   ```sh
   python manage.py parser_explain vendor_energy.py
   ```

   It prints the configured directory and a privacy banner, then the family, version and
   revision it read, or the loader's rejection code with its cause and fix. Nothing is
   recorded either way.

3. **Try** the whole installed set against the stored original of a document, with the
   evidence lines when the parser needs to see what the reader actually read:

   ```sh
   python manage.py parser_try --document <id> --lines
   ```

4. **Publish** the file for the serving worker: redeploy the parser directory or restart
   the service.

5. **Gate** the installed set. `--check` fails on a load error, a rejected file, a
   configured vendor format with no installed parser, or an unreadable host implementation
   digest:

   ```sh
   python manage.py parsers --check
   ```

6. **Select the format** on the vendor in Administration, if this family has never been
   selected there. The family choices come from the installed set.

7. **Re-parse** the affected documents explicitly. An upload does not do it, an attempt is
   immutable, and a document keeps its old proposal until it is re-parsed:

   ```sh
   python manage.py parse_documents <id>
   ```

   Without a terminal, the **Documents** list shows which documents the change
   invalidated: its **Parser** column marks them **Stale** and the **Stale** filter selects
   them, clearing the default **Needs attention** filter because an invalidated document is
   usually approved and done. Select the rows and press **Re-parse selected**; each row
   carries the extraction revision the page rendered, so a document re-parsed elsewhere
   since the page loaded is reported instead of overwritten, and at most 25 rows are
   accepted per submit.

8. **Review** the new proposal and approve or correct it. A retained correction only
   accepts the parser it recorded.

Only step 4 needs a restart, and only for the long-running worker: every
`docker compose run --rm` invocation builds a fresh registry and sees an edited file
immediately. `parser_try` prints the directory it loaded on its first line, so a directory
that was never switched to the authoring path is visible there instead of in a puzzling
match list.

## Vendor prerequisites

Two configuration facts decide whether a vendor's invoice routes, and both are cheaper to
get right before the first upload than to diagnose afterwards.

Enter the issuer identifiers as the vendor prints them, in normalized form: the
organization number without spaces or hyphens (`5560000000`) and the VAT identifier with
its `SE` prefix and twelve digits (`SE556000000001`). The form strips spaces and hyphens and
uppercases organization and VAT values on save, so `556000-0000` is stored as `5560000000`;
recognition normalizes the value it reads the same way and looks the pair up as stored.

Recognition needs them because the vendor it returns is what limits routing. Without a
recognized vendor, every installed family is offered to the matchers and the proposal
carries no vendor and therefore no property assignment; with one, only the families
selected on that vendor are offered. Identifiers also cannot belong to two vendors, so a
value copied from a subcontractor or a service company named on a billing page does not
merely fail to help, it makes the vendor ambiguous.

Tick at least one invoice format on the vendor. This is the empty-formats trap: a
recognized vendor with no format selected offers nothing to the matchers, so the attempt
records no match and the document reports **Invoice layout is unsupported** even though a
would-be parser matches the same pages. `parser_try` makes the state explicit instead,
listing every installed parser with `routed` or `not routed` and warning that the vendor
has no invoice formats selected; the message a recorded attempt shows cannot say it,
because the unselected family is skipped before its matcher runs. The fix is one tick in
Administration, then a re-parse.

Recognition reads the cover and the F-skatt footer only, and nothing else on the document
is evidence:

- On the first page, a labelled organization field and a labelled VAT field, in whichever
  of the Swedish label spellings the shipped patterns accept, including a labelled VAT
  value placed on the following row within 20 points of its label.
- In a tax footer block, an organization number written as `NNNNNN-NNNN` or a `SE` VAT
  identifier, but only on a line within 40 points of an F-skatt anchor and only low on the
  page: at or below 500 points from the top of the first page, and at or below 700 points
  on a later one.

Filenames, recipient addresses, customer accounts, contract numbers and unlabelled numbers
in service specifications never identify a vendor, and an unlabelled VAT number in a totals
table is not issuer evidence either. Two matching vendors make the document ambiguous and
none makes it unknown; both are review reasons, not parse failures.

## Rejection codes

The loader reports what it rejected with a bounded code: for a file, its name and one short
word, with no exception text, no path and no source line, and one code alone when the whole
directory failed. The same code reaches the `parsers` command, the `/parsers/` page and an
attempt's recorded routing. Each code below carries the cause and the fix the application
shows for it, and the `/parsers/` page renders both beside the code it rejected.

A file rejected while loading:

| Code | Cause | Fix |
| --- | --- | --- |
| `import_failed` | The module raised while being executed, or a sibling it imports never loaded. | Run the file's own code to see the error; fix the module or the rejected sibling. |
| `invalid_family` | FAMILY is missing, not a string, empty, over 40 characters or not [a-z][a-z0-9_]*. | Set FAMILY to lowercase [a-z][a-z0-9_]* at most 40 characters long. |
| `invalid_version` | VERSION is missing, not a string, empty, over 40 characters or not an identifier. | Set VERSION to [A-Za-z0-9][A-Za-z0-9._+-]* with at most 40 characters. |
| `invalid_revision` | REVISION is missing, not a string, empty, over 80 characters or not an identifier. | Set REVISION to [A-Za-z0-9][A-Za-z0-9._+-]* with at most 80 characters. |
| `invalid_api_version` | API_VERSION is absent or not a plain int, so the contract cannot be read. | Declare API_VERSION = 1 as an int literal; a bool, float or string is rejected. |
| `api_version_mismatch` | The declared API_VERSION is not 1, the version this host implements. | Declare API_VERSION = 1, or install the host release that implements your version. |
| `invalid_matches` | matches is missing, not callable, or cannot take one positional page list. | Define matches(pages) and return exactly True or False. |
| `invalid_parse` | parse is missing, not callable, or cannot be called as parse(pages, candidate=None). | Define parse(pages, candidate=None) and return a Candidate. |
| `invalid_read_header` | read_header is present but cannot be called with one positional page list. | Define read_header(pages), or remove the name to skip the header hook. |
| `invalid_configure_sections` | configure_sections is present but does not accept the documented arguments. | Accept pages, sections, context, and the operation, section_ids, configuration keywords. |
| `invalid_filename` | A .py file's stem is not a Python identifier, so it cannot name a module. | Rename the file so its stem matches [A-Za-z_][A-Za-z0-9_]*. |
| `duplicate_family_version` | Two installed files declare the same FAMILY and VERSION, so the later one loses. | Keep one file per family and version; give a new layout its own VERSION. |
| `symlink` | The entry is a symbolic link, which the loader never follows. | Replace the link with the real file, or move it out of the parser directory. |
| `not_regular` | The entry is not a regular file: a directory, device, socket or pipe. | Move or remove the entry, so only regular .py files are installed. |
| `too_large` | The source is larger than the 1 MiB cap the loader reads. | Keep each source at or below 1 MiB; move data out of the module. |
| `unreadable` | The file exists but could not be read, so no source snapshot was taken. | Check that the application user may read the file. |
| `directory_missing` | The configured parser directory does not exist. | Create the directory named by HOUSE_BILLS_PARSER_PLUGINS, or leave it unset. |
| `directory_not_a_directory` | The configured parser path exists but is a file, not a directory. | Point HOUSE_BILLS_PARSER_PLUGINS at a directory, or leave it unset. |
| `directory_unreadable` | The directory exists but cannot be listed, so no file was inspected. | Check the read and execute permission the application user has on it. |
| `too_many_files` | More than 64 .py files are installed in the parser directory. | Keep 64 files or fewer; move retired layouts into a directory of their own. |
| `discovery_failed` | Discovery raised unexpectedly, so the loader reported no parsers. | Run the parsers command for the codes behind this failure, then fix that file. |

A matcher that did not answer during matching; the parser is excluded and the rest keep
working:

| Code | Cause | Fix |
| --- | --- | --- |
| `exception` | The parser's matches call raised, so the layout counted as no match. | Catch the parse error inside matches and return False instead of raising. |
| `invalid_result` | matches returned neither True nor False, so the result was discarded. | Return exactly True or False from matches, never None or another value. |

`bills/parser_codes.py` is the authored copy of both tables, this document reproduces it,
and a doc-drift test keeps the two identical. To see which code one file produces and what
to change, run `python manage.py parser_explain <file>`, which loads that one file under a
private namespace and prints its identity or its code with the cause and fix above.

## Troubleshooting

| Symptom | Cause | Next step |
| --- | --- | --- |
| The document says **Invoice layout is unsupported** while `parser_try` lists a match | The recognized vendor has no invoice format selected, so the family is skipped before its matcher runs | **Recorded routing** on the document page says **No format selected on this vendor, so no parser was run** and links to the vendor; tick the format there, then re-parse; see [vendor prerequisites](#vendor-prerequisites) |
| The ambiguity message names two matches | Matcher overlap: both `matches` functions accept the same pages, usually because one is too loose about a shared label | Tighten the narrower parser's `matches`, or give the new structure its own version; see [family, version and revision](#family-version-and-revision) |
| `parser_try --lines` shows no lines at all, and the attempt reports **PDF has no readable text. Manual review is required.** | A scanned PDF has no text layer, and OCR is out of scope | Enter the invoice manually; a parser needs text to match |
| The parser loads but the proposal is rejected as malformed | Candidate contract: an unsupported unit, a duplicate section ID, too many sections or usages, or an unserializable value | Compare the returned candidate with [the result contract](parser-results.md) |
| `import_failed` with no further detail | The loader records the code only, by design, so the module's own error is the only source of detail | `python manage.py parser_explain <file>` for the code with its cause and fix; then run the file's own code |
| A document still shows an old proposal after a parser change | The attempt is immutable; installing a file, restarting the worker or re-parsing another document never rewrites it | The **Documents** list marks the row **Stale**; re-parse it there, or with `python manage.py parse_documents <id>`, and review the new proposal |
| A retained correction is refused because the host implementation changed | The recorded host implementation digest no longer matches the running code, so the correction cannot verify the code that would apply it | Re-parse and review a new proposal first, then correct from that one; the message names it and says to re-parse, see [re-parsing and stale forms](review.md#re-parsing-and-stale-forms) |

## Public API reference

`bills.parsing.api` is the whole public surface, and everything else under `bills.parsing` is
internal: importing it works today and breaks without an API version bump. `API_VERSION = 1`
pins the names, signatures and value conventions below. Each signature is rendered from
`inspect.signature` with annotations left out and a class or function default shown by its
`__name__`, so `convert=str` and `decode=text`; a drift check compares each code span with the
live signature. The six names that are not callable (`AMOUNT`, `DATE`, `NUMBER`, `PERIOD`,
`QUANTITY`, `API_VERSION`) name their kind of value and defining module in the first cell
instead, because `inspect.signature` raises `TypeError` for them.

| Name and signature | Returns | What it does | Failure |
| --- | --- | --- | --- |
| `AMOUNT` — compiled pattern from bills.parsing.common | `re.Pattern` | Finds an amount followed by `kr` and captures it as the named group `amount`, with a left boundary that refuses a start inside a digit run or after a comma or full stop. | None; filter every match through `valid_number` before reading it as a value. |
| `API_VERSION` — int constant 1 from bills.parsing.api | `int` | The API version a parser must declare as its own `API_VERSION`; a module declaring another value is rejected before it reaches the registry. | None; the mismatch fails at load. |
| `DATE` — str fragment from bills.parsing.normalization | `str` | Regex fragment for an ISO date or a day, Swedish month name and year, for interpolation into a parser pattern. | None; it matches text only and validates no month. |
| `NUMBER` — str fragment from bills.parsing.normalization | `str` | Regex fragment for a signed amount with optional space-grouped thousands and an optional decimal comma or point. | None; `money` or `quantity` rejects the captured text. |
| `PERIOD` — compiled pattern from bills.parsing.normalization | `re.Pattern` | Finds two `DATE` values separated by ` - `, capturing them as `start` and `end`. | None; `source_period` validates the pair. |
| `QUANTITY` — compiled pattern from bills.parsing.layout_helpers | `re.Pattern` | Finds an amount and one of the units `kWh`, `m3`, `m³` and `kg`; group 1 is the amount, group 2 the printed unit. | None; `unit` rejects a unit outside the vocabulary. |
| `Candidate(layout_family, layout_version, parser_revision, reference, invoice_date, due_date, currency, net_minor, vat_minor, rounding_minor, invoice_total_minor, amount_due_minor, header_evidence, identifiers=<factory>, sections=<factory>, issues=<factory>, requires_review=True)` | `Candidate` | One extraction proposal: identity, header fields, identifiers, sections and issues, where `to_dict()` renders dates as ISO strings and adds each section's `category` and electricity `subcategory`. | None on construction; validation later rejects an unbounded or unserializable candidate. |
| `Evidence(page, text, bbox)` | `Evidence` | Frozen source line: 1-based page, the text as read and its `(x0, top, x1, bottom)` box, so a value can cite its line and stay hashable. | None; validation checks the page number, the text length and four finite box numbers. |
| `Identifier(kind, value, evidence)` | `Identifier` | Frozen printed identifier with its kind, the value as printed and the line it was read from. | None; validation bounds the length of kind and value. |
| `Section(section_id, service, identifiers, usages=<factory>, start=None, end=None, period_evidence=None, net_minor=None, vat_minor=None, gross_minor=None, tax_evidence=None, total_evidence=None, subcategory='')` | `Section` | One billing section: id, service, identifiers, usages, billing period, net/VAT/gross in öre, period/tax/total evidence and subcategory. | None; the mutable section is checked only when the candidate is validated. |
| `Usage(utility, unit, quantity_milli, start, end, basis, evidence, subcategory='')` | `Usage` | Frozen billed usage with a thousandths quantity, its period, the printed basis and the line it came from. | None; validation rejects a utility or unit outside the closed vocabulary. |
| `anchor(line, label)` | `bool` | True when the line's normalized text equals the label, ignoring case and a trailing full stop or colon. | None. |
| `capture(candidate, field, lines, pattern, convert=str, *, group=1, decode=text, optional=False)` | `None` | Sets the field attribute and its header evidence from the first matching line, records `Ambiguous <field>` when matching lines disagree and stays silent on a miss with `optional=True`. | Never raises; records `Missing or invalid <field>` instead. |
| `configure(candidate, pages, section_properties, *, family, version, operation, section_ids, configuration)` | `(dict, list)` | Runs the exact recorded family/version's `configure_sections` hook, checks that it only repartitioned the requested operation's own service, and returns the new property mapping and warnings. | Raises `ContractError` for an unsupported operation, an uninstalled parser, an invalid selection or configuration, or an out-of-scope effect, after restoring the candidate and mapping. |
| `cost_period(section, periods)` | `None` | Sets the section to the earliest start and latest end of the mapping's `(start, end)` keys and takes the first evidence as `period_evidence`. | None; an empty mapping leaves the section unchanged. |
| `due_amount(candidate, lines, *, decode=text)` | `None` | Reads `Belopp att betala` with an amount on the same line, or a standalone amount within one line and 20 points of it, into `amount_due_minor`. | Never raises; records `Ambiguous amount_due_minor` or `Missing or invalid amount_due_minor`. |
| `empty_header(pages, family, version, revision)` | `Candidate` | Builds a candidate with the given identity, no header values and currency `SEK`. | Never raises; a printed `EUR`, `USD`, `NOK` or `DKK` adds an `Unsupported currency` issue. |
| `find(lines, pattern)` | `(re.Match, Evidence)` | Returns the first match of the pattern and the line it was found on, searching each line's normalized text case-insensitively. | Raises `ValueError` reading `Missing required field: <pattern>`. |
| `header(pages, family, version='v1', revision='2')` | `Candidate` | Extracts the labelled Swedish header: reference, invoice date from page 1, due date, the horizontal totals row or the labelled net/VAT/rounding/amount-due lines, and an optional customer account. | Never raises; a missing, ambiguous or invalid field becomes an issue. |
| `identity_fields(candidate, pages, reference, *, decode=text, due=None)` | `None` | Captures the reference with spaces removed, the invoice date from page 1, an optional due date and the first `Kundnummer` account identifier. | Never raises; missing or invalid fields become issues. |
| `installation(candidate, section, lines, pattern='Anläggnings[- ]?ID\\s*:?\\s*((?:\\d\\s*){18})\\b', *, decode=text)` | `None` | Appends one `installation` identifier to the section when exactly one distinct value matches the default 18-digit installation pattern. | Never raises; otherwise records `Missing or ambiguous installation in <section>`. |
| `last_money(line)` | `int` | Reads the final amount of the line in öre, with no fallback to an earlier match on that line. | Raises `Missing monetary amount` or `Invalid monetary amount`. |
| `money(value)` | `int` | Converts a printed amount to öre with an exact integer scale, so an overprecise fraction is refused rather than rounded. | Raises `Invalid Swedish number`, `Invalid number` or `Value exceeds precision for scale 100`. |
| `normalized_text(value)` | `str` | Replaces an en or em dash with a hyphen and collapses every whitespace run to one space. | None. |
| `price_quantities(candidate, section, lines, item, *, decode=text)` | `dict` | Collects the billed `kWh` of every line the `item` pattern matches, keyed by the quantity in thousandths and valued by its line. | Never raises; records `Invalid billed electricity consumption` or `Inconsistent billed kWh`. |
| `quantity(value)` | `int` | Converts a printed quantity to thousandths with an exact integer scale. | Raises `Invalid Swedish number`, `Invalid number` or `Value exceeds precision for scale 1000`. |
| `reconcile(candidate)` | `Candidate` | Adds issues for a missing section, an incomplete section, a gross mismatch, an invalid period or usage and every allocation, net, VAT and header mismatch, then deduplicates them. | Never raises; it returns the same object with the issues appended. |
| `source_date(value)` | `date` | Reads an ISO date or a day, month name and year, accepting any longer Swedish month name by its first three letters. | Raises `Unknown Swedish month`, or the date's own `ValueError` for an impossible day. |
| `source_period(value, *, end_inclusive=False)` | `(date, date)` | Reads the first explicit period from the normalized text; `end_inclusive` adds one day to the end. | Raises `Missing explicit service period` or `Service period must have positive duration`. |
| `split_electricity_demand(candidate, pages, section_ids=None)` | `(dict, list)` | Host-invoked: moves each printed `Effektavgift` fee into its own `electricity` allocation with the printed period and optional `kW`, apportions the printed VAT exactly and leaves the remaining net in the network section. | Never raises; a section that cannot be split keeps its combined cost and contributes a warning. |
| `split_waste_costs(candidate, pages, tracked_sections)` | `(dict, list)` | Host-invoked: splits only explicitly billed waste fractions out of a tracked collection section, keeps the remaining fees in `waste_collection` and apportions the printed VAT exactly. | Never raises; a section that cannot be split keeps its combined cost and contributes a warning. |
| `starts(line, *labels)` | `bool` | True when the line's normalized text starts with any label, compared casefolded. | None; no label gives `False`. |
| `tax_basis(candidate, lines, pattern)` | `None` | Sets `net_minor` from group 1 and `vat_minor` from group 2 of the same labelled pattern. | Never raises; a missing or invalid value becomes an issue. |
| `text(line)` | `str` | Returns the line's normalized text for matching, while the evidence keeps the original text. | None. |
| `unit(value)` | `str` | Maps a case-insensitive spelling to the canonical `kWh`, `kW`, `m3` or `kg`. | Raises `Unsupported usage unit`. |
| `valid_number(value, match, amount=None)` | `bool` | True unless the match starts inside a number or only continues a split tail; the third argument is the amount for a pattern whose match starts at a label. | None. |
| `waste_cost_subcategory(source_texts)` | `str` | Classifies a printed waste cost block: one fraction when its contract line names it, otherwise `tank_emptying`, `tradgardsavfall` or `waste_collection`. | None; a mixed or unspecified block stays unclassified as `""`. |
| `waste_subcategory(source_text)` | `str` | Reads an explicit waste type at the start of a billed usage row as `restavfall`, `matavfall` or `tradgardsavfall`. | None; a row without one gets `""`. |

## Evidence rules

`Evidence` is the frozen record of one extracted line: `page` is the 1-based page number,
`text` is the line as the reader extracted it, and `bbox` is `(x0, top, x1, bottom)` in PDF
points measured from the page's top-left corner, each number rounded to three decimals. The
box locates a line on its page and carries no billing meaning of its own; a parser may use it
to pair a label with a nearby value, as `due_amount` does with a 20-point vertical distance.
Every value a candidate records is expected to cite the line it was read from, which is what
makes a later review show the source of an amount, a period or an identifier.

`bills.parsing.reader.read_pdf` opens the document with an empty password, refuses a document
with more than 100 pages, and clusters each page's characters into lines with
`extract_text_lines(return_chars=False, y_tolerance=4)`. A tolerance of 4 points groups text
whose baselines sit within 4 points of each other into one line and splits anything further
apart, so two columns printed on the same baseline arrive as a single line: match labels and
values across the whole line instead of assuming reading order, and use `bbox` when the
horizontal position matters. One page is one `list[Evidence]` in reading order and the whole
document is one entry per page, an empty page being an empty list. A failure raises
`PDFReadError` with the pages read so far, and the host keeps those partial pages, so a
damaged final page still yields every page before it.

Parsers receive copies of the page lists: `extract` passes `[list(page) for page in pages]` to
recognition, to matching, to `read_header`, to `parse` and to the configuration hook, so a
parser may reorder, filter or append to its own page lists without reaching the reader's
snapshot or another parser's view. The `Evidence` lines inside those lists are frozen and
shared, so their text and box cannot change after the read; a line kept as a set member or a
dict key stays stable. The reader's snapshot is immutable for the whole attempt: the recorded
evidence, the value a candidate cites and a later re-parse all describe the same lines.

## Privacy

Authoring a parser means working with invoice text, and local work leaks it easily. A parser
runs in the application process, so anything it prints or raises appears in the output of
`python manage.py parse_documents`, in a `parsers --check` run, in the container log or in a
local traceback. A candidate printed for inspection carries the printed line text in its
evidence fields, and a traceback carries a source line of the parser and, depending on the
exception, the value it had just read. Treat that output as the invoice it came from.

Keep the parser under development and every scratch file holding real invoices outside the
tracked tree: in an ignored directory such as `private/parsers` or `test-data/`, or in an
operator parser directory on another path (see `HOUSE_BILLS_PARSER_PLUGINS`).
`docs/examples/parsers/` is tracked and reviewed, so it holds wholly synthetic examples only:
a parser for a real vendor never lands there, and a real invoice never becomes a test fixture.
`.gitignore` already covers `private/`, `test-data/`, `data/`, `*.pdf` and `*.csv`, and
`python tools/check_no_private_data.py --untracked` reports a private-named path or a
private-content pattern in anything git would commit; it cannot recognise invoice text, which
is why such a file must stay ignored rather than be committed and checked.

Never paste command output, a traceback, a candidate dump or an extracted line into an issue, a
pull request, a review comment, a commit message or a CI artifact. Reproduce the failure with
a wholly synthetic page list instead. The same rule holds for the source itself: a parser must
not encode private labels — a customer or company name, an address, a reference or contract
number, a meter, installation or property designation, or a person's name. Matching uses the
printed structure and the shipped generic Swedish labels; anything narrower turns a private
value into a permanent, fingerprinted line of code that is hard to remove and easy to paste
elsewhere. Host diagnostics follow the same rule already: a failure records a parser identity
and a stage, not exception text, paths, source snippets or local values (see
[fingerprints and failure isolation](#fingerprints-and-failure-isolation)).
