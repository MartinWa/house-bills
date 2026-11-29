"""The one authored table of loader rejection codes, with cause and fix text.

`docs/parser-authoring.md` reproduces this table for the reference document, and a
doc-drift test keeps the two in step, so the `parsers` command and the `/parsers/` page
cannot describe the same code differently.

This module is the copy a web view imports, so it holds no printing, no formatting, no
invoice data, no filesystem access and no Django import: importing it can neither render
nor read anything. Every string here is short, bounded, printable text that is safe to
place in HTML, because a cause says what the loader found and a fix says what the author
should change: no paths, no exception text, no invoice content.
"""

LOAD_CODES = {
    "import_failed": (
        "The module raised while being executed, or a sibling it imports never loaded.",
        "Run the file's own code to see the error; fix the module or the rejected sibling.",
    ),
    "invalid_family": (
        "FAMILY is missing, not a string, empty, over 40 characters or not [a-z][a-z0-9_]*.",
        "Set FAMILY to lowercase [a-z][a-z0-9_]* at most 40 characters long.",
    ),
    "invalid_version": (
        "VERSION is missing, not a string, empty, over 40 characters or not an identifier.",
        "Set VERSION to [A-Za-z0-9][A-Za-z0-9._+-]* with at most 40 characters.",
    ),
    "invalid_revision": (
        "REVISION is missing, not a string, empty, over 80 characters or not an identifier.",
        "Set REVISION to [A-Za-z0-9][A-Za-z0-9._+-]* with at most 80 characters.",
    ),
    "invalid_api_version": (
        "API_VERSION is absent or not a plain int, so the contract cannot be read.",
        "Declare API_VERSION = 1 as an int literal; a bool, float or string is rejected.",
    ),
    "api_version_mismatch": (
        "The declared API_VERSION is not 1, the version this host implements.",
        "Declare API_VERSION = 1, or install the host release that implements your version.",
    ),
    "invalid_matches": (
        "matches is missing, not callable, or cannot take one positional page list.",
        "Define matches(pages) and return exactly True or False.",
    ),
    "invalid_parse": (
        "parse is missing, not callable, or cannot be called as parse(pages, candidate=None).",
        "Define parse(pages, candidate=None) and return a Candidate.",
    ),
    "invalid_read_header": (
        "read_header is present but cannot be called with one positional page list.",
        "Define read_header(pages), or remove the name to skip the header hook.",
    ),
    "invalid_configure_sections": (
        "configure_sections is present but does not accept the documented arguments.",
        "Accept pages, sections, context, and the operation, section_ids, configuration keywords.",
    ),
    "invalid_filename": (
        "A .py file's stem is not a Python identifier, so it cannot name a module.",
        "Rename the file so its stem matches [A-Za-z_][A-Za-z0-9_]*.",
    ),
    "duplicate_family_version": (
        "Two installed files declare the same FAMILY and VERSION, so the later one loses.",
        "Keep one file per family and version; give a new layout its own VERSION.",
    ),
    "symlink": (
        "The entry is a symbolic link, which the loader never follows.",
        "Replace the link with the real file, or move it out of the parser directory.",
    ),
    "not_regular": (
        "The entry is not a regular file: a directory, device, socket or pipe.",
        "Move or remove the entry, so only regular .py files are installed.",
    ),
    "too_large": (
        "The source is larger than the 1 MiB cap the loader reads.",
        "Keep each source at or below 1 MiB; move data out of the module.",
    ),
    "unreadable": (
        "The file exists but could not be read, so no source snapshot was taken.",
        "Check that the application user may read the file.",
    ),
    "directory_missing": (
        "The configured parser directory does not exist.",
        "Create the directory named by HOUSE_BILLS_PARSER_PLUGINS, or leave it unset.",
    ),
    "directory_not_a_directory": (
        "The configured parser path exists but is a file, not a directory.",
        "Point HOUSE_BILLS_PARSER_PLUGINS at a directory, or leave it unset.",
    ),
    "directory_unreadable": (
        "The directory exists but cannot be listed, so no file was inspected.",
        "Check the read and execute permission the application user has on it.",
    ),
    "too_many_files": (
        "More than 64 .py files are installed in the parser directory.",
        "Keep 64 files or fewer; move retired layouts into a directory of their own.",
    ),
    "discovery_failed": (
        "Discovery raised unexpectedly, so the loader reported no parsers.",
        "Run the parsers command for the codes behind this failure, then fix that file.",
    ),
}

MATCH_FAILURES = {
    "exception": (
        "The parser's matches call raised, so the layout counted as no match.",
        "Catch the parse error inside matches and return False instead of raising.",
    ),
    "invalid_result": (
        "matches returned neither True nor False, so the result was discarded.",
        "Return exactly True or False from matches, never None or another value.",
    ),
}


def cause_and_fix(code):
    """The (cause, fix) pair for a load code or a match failure; empty for an unknown one."""
    return LOAD_CODES.get(code) or MATCH_FAILURES.get(code) or ("", "")


def cause(code):
    """What the loader or the matcher found, or an empty string for an unknown code."""
    return cause_and_fix(code)[0]


def fix(code):
    """What the author should change, or an empty string for an unknown code."""
    return cause_and_fix(code)[1]
