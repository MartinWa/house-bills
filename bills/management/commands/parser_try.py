"""Diagnose parser routing for local PDFs; the output can contain invoice text."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bills import parser_authoring
from bills.models import Document


class Command(BaseCommand):
    help = (
        "Report what the installed parsers would extract from PDFs, beside the attempt each "
        "document recorded. Nothing is written and no document state changes."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--pdf",
            action="append",
            default=[],
            metavar="PATH",
            help="Read this PDF file; repeat the option for more sources.",
        )
        parser.add_argument(
            "--document",
            action="append",
            default=[],
            type=int,
            metavar="ID",
            help="Read the stored original of this document; repeat for more sources.",
        )
        parser.add_argument(
            "--lines",
            action="store_true",
            help="Print the page, box and text of every line this run read.",
        )
        parser.add_argument(
            "--grep",
            default="",
            metavar="TEXT",
            help="With --lines, keep only the lines whose text contains TEXT.",
        )
        parser.add_argument(
            "--max-lines",
            type=int,
            default=200,
            metavar="N",
            help="With --lines, print at most N lines per source (default 200).",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help=(
                "Print the candidate dict after each source, with routing under its routing "
                "key; a local aid, not a contract."
            ),
        )

    def handle(self, *args, **options):
        if options["max_lines"] < 1:
            raise CommandError("Give --max-lines a positive count.")
        documents, pdfs = self._sources(options)
        trials = [parser_authoring.try_source(document_id=pk) for pk in documents]
        trials += [parser_authoring.try_source(pdf_path=path) for path in pdfs]
        for line in parser_authoring.header_lines(trials[0]):
            self.stdout.write(line)
        for trial in trials:
            for line in parser_authoring.source_lines(trial):
                self.stdout.write(line)
            if options["lines"]:
                rows = parser_authoring.line_rows(
                    trial, grep=options["grep"], max_lines=options["max_lines"]
                )
                for line in rows:
                    self.stdout.write(line)
            if options["json"]:
                self.stdout.write(parser_authoring.json_text(trial))
        for line in parser_authoring.closing_lines():
            self.stdout.write(line)
        if not parser_authoring.all_succeeded(trials):
            raise CommandError("At least one source was not uniquely routed and parsed.")

    def _sources(self, options):
        """Validate every source argument before the first PDF is read."""
        documents = list(dict.fromkeys(options["document"]))
        pdfs = list(dict.fromkeys(options["pdf"]))
        if not documents and not pdfs:
            raise CommandError("Give at least one --pdf PATH or --document ID.")
        missing = [pk for pk in documents if not Document.objects.filter(pk=pk).exists()]
        if missing:
            raise CommandError(f"No document with ID {', '.join(map(str, missing))}.")
        absent = [path for path in pdfs if not Path(path).is_file()]
        if absent:
            raise CommandError(f"No such PDF file: {', '.join(absent)}.")
        return documents, pdfs
