# House Bills

A small, self-hosted application for reviewing Swedish utility PDF invoices and
tracking household costs and billed consumption. Upload an invoice, check the
proposed values against the original, then approve it for reporting.

House Bills is a personal, early-stage project. It uses deterministic local
parsers and explicit approval. Original PDFs, configuration and billing records
stay in private installation storage. The application has no telemetry, cloud
extraction service or runtime CDN dependencies.

## What it does

- Configure properties, vendors, issuer identification and invoice property rules; see [configuration and the data model](docs/data-model.md).
- Upload PDFs, review extracted proposals and approve invoices, with corrections, manual entry and re-parsing; see [parsing](docs/parsing.md), [uploads](docs/ingestion.md) and [review](docs/review.md).
- Track missing combined bills and report approved costs and consumption; see [reporting](docs/reporting.md).
- Add invoices without an original PDF, such as historical ledger entries; see [manual invoices](docs/review.md#manual-invoices-without-an-original).
- Back up the database and originals and restore into a clean instance; see [backup and recovery](docs/backup-and-recovery.md).
- Automate configuration, ingestion, review and approved reports through a versioned HTTP API; see [API](docs/api.md).

## Quick start

Use Linux containers with a running Docker daemon, including when editing on
Windows. From a checkout:

```sh
docker compose -f compose.development.yaml up --build -d house-bills
docker compose -f compose.development.yaml exec house-bills python manage.py createsuperuser
```

Open <http://localhost:8001/> and follow [getting started](docs/getting-started.md).
For a private production installation, see [deployment](docs/deployment.md).

## Documentation

Using the app:

- [Getting started](docs/getting-started.md)
- [Uploads and private originals](docs/ingestion.md)
- [Review, approval and correction](docs/review.md)
- [Approved reporting](docs/reporting.md) and [SQL examples](docs/reporting-examples.sql)
- [Parser guide](docs/parsing.md)

Running the server:

- [Deployment](docs/deployment.md)
- [Backup and recovery](docs/backup-and-recovery.md)
- [API](docs/api.md) and [OpenAPI schema](docs/api/openapi.json)
- [Security expectations](SECURITY.md)

Contributing:

- [Contributing](CONTRIBUTING.md), [development checks](docs/development.md) and [parser authoring](docs/parser-authoring.md)
- [Contributor license agreement](CLA.md)

## Limits and documentation

- This is a shared private installation: signed-in users can access its billing
  records. It has no tenant or per-property isolation. Parsing is synchronous;
  NAS timing has not been measured. Reports use invoice dates for costs and whole
  billed consumption periods, without calendar-month proration; remaining fee
  details stay in the original PDF.
- The only outbound request the application itself makes is the optional release
  update check against the GitHub API (api.github.com), enabled by default and
  disabled with `HOUSE_BILLS_UPDATE_CHECK=false`.
- Folder import, historical OCR, Grafana access transport and an in-application
  extension/package system are not implemented. The image ships no parser code:
  every invoice layout is installed from an operator-managed, read-only directory
  of single-file parsers; see [installed parsers](docs/parser-authoring.md#installed-parsers)
  and the reviewed examples in [`docs/examples/parsers/`](docs/examples/parsers).
- Release publishing is configured, but the first published image and NAS
  verification are pending; local production builds and the automated checks
  support evaluation with synthetic data. See [development](docs/development.md).

## License

House Bills is source-available under [PolyForm Noncommercial 1.0.0](LICENSE).
Noncommercial use needs nothing further; commercial use requires a separate paid
license from the copyright holder, arranged through the repository's Discussions.

See [NOTICE](NOTICE) for attribution and the boundary for independently authored
parsers and separately licensed dependencies.

Contributions are accepted under [CLA.md](CLA.md), which keeps the contributor's
copyright and grants the project the rights that dual licensing needs.
