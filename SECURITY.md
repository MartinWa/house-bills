# Security

## Self-hosting

House Bills is intended for a small, trusted, private self-hosted installation.
Keep it behind private HTTPS access and an existing managed reverse proxy, with
no published application port or router forwarding. Run a configured non-root
user on host-local storage and follow the [deployment guide](docs/deployment.md).
SQLite WAL storage must not be an SMB/NFS share mounted from another host.

Authentication protects application pages and original PDF viewing/downloads.
Every signed-in user can access billing records; there is no tenant or
per-property isolation. Staff configuration additionally uses Django model
permissions. Restrict accounts, application access and proxy peers to trusted users.

Sign-in is rate limited in the application, on both `/login/` and the admin
sign-in: five failed passwords for one username and connection address refuse further
attempts for that pair for up to one hour, a successful sign-in resets the count, and a
blocked retry neither extends the lockout nor adds a row. Expiry is per row, not per
failure: each counted failure refreshes the timestamp of the row for that username,
address and user agent, and the failures in one row age out together one hour after its
most recent counted failure, so the lockout can end before the full hour. The address is
the connection's peer address, which Waitress resolves from the trusted proxy's
`X-Forwarded-For` when `HOUSE_BILLS_TRUST_PROXY` is enabled, so a caller cannot pick its
own bucket by sending that header; a wildcard or untrusted proxy peer could still forge
it (evasion only; see the proxy trust warning in the
[deployment guide](docs/deployment.md)).

Under these settings the only authentication record axes writes is that lockout counter
row, with the request data it filters before writing it, kept until it expires and
removed during later authentication activity; a backup taken while a lockout is active
can therefore contain it. Database logging of individual events is off
(`AXES_ENABLE_ACCESS_FAILURE_LOG = False` and `AXES_DISABLE_ACCESS_LOG = True`), yet axes
still emits each failure and each successful sign-in at INFO, which the `axes` logger
writes to the container log: only the database rows are gone, not the log records. This
covers axes records only: Django itself still stores login sessions and each account's
last sign-in timestamp, and backups contain both. No separate reverse-proxy throttle is
required, though one remains compatible.

Originals, extracted evidence, identifiers, accounts and approval history stay in
local private storage. Static serving does not expose originals. The application
does not send telemetry or make outbound extraction/API calls, and serves its
own frontend assets, except the optional release update check that queries the
GitHub releases API (api.github.com) for the newest stable version while
HOUSE_BILLS_UPDATE_CHECK is not false (default on). Dependency installation,
image pulls, CI and operator-run audits require external access. Operator-added
software can change that boundary.
Opening PDFs also relies on the browser's PDF viewer. Chromium's built-in viewer
ignores a response's CSP sandbox, so that header protects clients which do apply CSP
to plugin documents; the viewer's own isolation is the practical boundary.

Treat databases, originals, environment files, staging receipts and backups as
sensitive. Backup packages include accounts, password hashes, sessions and
operator-selected recovery configuration. Protect permissions, copies and
encryption according to your installation. Accept backups only from trusted
storage: checksums detect corruption and do not authenticate the publisher.
Verify a clean restore before real-data use and before relying on a new backup
procedure. See [backup and recovery](docs/backup-and-recovery.md).

The image ships no parser code. Every parser is installed by the operator, so all parser
code is executable Python outside this repository's review and runs with application
privileges, including access to files, configuration and the database. A parser can read
invoices and secrets, change records, delete writable files and use the process's network
access, including outbound connections. Python imports, private module names, API checks
and source fingerprints are not a sandbox and do not
restrict those privileges. Review code and dependencies before mounting it,
test against wholly synthetic documents in a disposable container with no real data or
production secrets, and retain the reviewed source, version and digest for rollback.
Fingerprints identify executed source; they provide no signature, author authentication
or safety assurance. Distributable plugin packaging — metadata, signing and trust on
upgrade — remains deliberate later work; today an install is a reviewed directory mounted
read-only, replaced by redeploying the same reviewed files. The examples in
`docs/examples/parsers/` are reviewed in this repository but are no safer once copied:
audit local changes too.

Parser installation is an operator deployment action: there is no
web, admin or API code upload, source editor, caller-selected import path, runtime
package installation or automatic update. Vendor format configuration may select
only families already installed in the registry; invoice names, contents and database
records never determine source paths. Mount parser code read-only from an operator-owned
host directory outside `APP_DATA_PATH`, with no writable alias elsewhere in the
container and protected parent directories. `compose.parser-plugins.yaml` supplies the
`/parsers` mount and the `HOUSE_BILLS_PARSER_PLUGINS` setting; leaving it unset parses
nothing and stores uploads for manual review. Parser code is deliberately not part of
backups or restore: redeploy the same reviewed directory with the image.

Enforceable controls are bounded: at most 64 top-level files and 1 MiB per source, only
regular files with Python-identifier names, no symlinks, directory-relative no-follow
checks on Linux, validated metadata and entry-point signatures, and rejection of
duplicate `(family, version)` identities. Configured paths equal to or inside
`DATA_DIR` or `MEDIA_ROOT`, including symlink aliases, are rejected; relative production
paths are rejected. Discovery and entry-point exception guards keep ordinary failures
from breaking startup or other documents, and host diagnostics use error codes and safe
parser identity/stage details instead of exception text, paths or source snippets. These
guards cannot contain arbitrary side effects, process termination, hangs or memory
exhaustion.

Keep the existing non-root user, capability drops, `no-new-privileges`, read-only image
filesystem and private HTTPS deployment. Set operator memory, CPU and PID limits; upload
byte and 100-page PDF limits still apply. These reduce host resource exposure but do not
stop a runaway parser from making the application unavailable, and HTTP/proxy or
thread-future timeouts cannot terminate Python execution. The private Compose bridge does
not block internet egress: restrict destinations at the host/network boundary when
needed. `HOUSE_BILLS_UPDATE_CHECK=false` disables only the host release check. Run
`python manage.py parsers --check` after deployment and treat its load errors and
unavailable vendor formats as deployment failures. Independently authored parsers retain
their own licenses; this does not reduce the privileges their code could exercise. Code
copied or derived from this project, including the shipped examples, remains subject to
`LICENSE`.

## Reporting vulnerabilities

Use the repository's [Security tab](https://github.com/MartinWa/house-bills/security)
for private vulnerability reporting when available. If unavailable,
[open an issue](https://github.com/MartinWa/house-bills/issues/new) requesting a private
contact channel without exploit details, credentials or invoice data. Use wholly
synthetic examples once a private channel has been agreed.

This personal project has no guaranteed response time, security support period
or service-level agreement. Evaluate updates before installing them; the maintainer
may only be able to address the current version.
