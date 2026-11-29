"""Load one parser file under a private namespace and explain the loader's verdict."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bills import parser_authoring
from bills.parsing.plugins import PluginRejected


class Command(BaseCommand):
    help = (
        "Load one file from the configured parser directory and print its family, version "
        "and revision, or the loader's rejection code with cause and fix. Nothing is recorded."
    )

    def add_arguments(self, parser):
        parser.add_argument("filename", help="File name inside the configured parser directory.")

    def handle(self, *args, **options):
        directory = str(getattr(settings, "HOUSE_BILLS_PARSER_PLUGINS", "") or "")
        for line in parser_authoring.directory_lines(directory):
            self.stdout.write(line)
        for line in parser_authoring.privacy_lines():
            self.stdout.write(line)
        filename = options["filename"]
        try:
            explanation = parser_authoring.explain_file(directory, filename)
        except PluginRejected as exc:
            raise CommandError(
                parser_authoring.refusal_message(directory, filename, exc.code)
            ) from None
        except parser_authoring.Refused as exc:
            raise CommandError(f"{directory or '(not configured)'}/{filename}: {exc}") from None
        for line in parser_authoring.explanation_lines(explanation):
            self.stdout.write(line)
        if explanation.identity is None:
            raise CommandError(
                f"{explanation.filename}: not loadable ({explanation.code or 'unknown'})."
            )
