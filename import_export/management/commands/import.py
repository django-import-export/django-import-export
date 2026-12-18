import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from import_export.command_utils import (
    get_default_format_names,
    get_format_class,
    get_resource_class,
)
from import_export.results import RowResult


class Command(BaseCommand):
    help = "Import data from various formats into a specified Django model."

    def add_arguments(self, parser):
        parser.add_argument(
            "resource",
            help="""The resource class or model class specified as a dotted path,
                    e.g., mymodule.resources.MyResource or auth.User.""",
        )
        parser.add_argument(
            "import_file_name",
            help="""The file to import from (use "-" for stdin).""",
        )
        parser.add_argument(
            "--noinput",
            "--no-input",
            action="store_false",
            dest="interactive",
            help="Do NOT prompt the user for input of any kind.",
        )
        parser.add_argument(
            "--raise-errors",
            action="store_true",
            help="Raise errors if encountered during execution.",
        )
        parser.add_argument(
            "-n",
            "--dry-run",
            action="store_true",
            help="Perform a dry run without making any changes.",
        )
        default_format_names = get_default_format_names()
        parser.add_argument(
            "--format",
            help=f"""The data format. If not provided, it will be guessed from the
            mimetype. You can use an available format ({default_format_names})
            or specify a custom format class using a dotted path
            (e.g., XLSX or mymodule.CustomCSV).""",
        )
        parser.add_argument(
            "--encoding",
            help="The character encoding of the data.",
        )

    def handle(self, *args, **options):
        interactive = options["interactive"]
        dry_run = options.get("dry_run")
        raise_errors = options.get("raise_errors")
        file_name = options.get("import_file_name")
        model_or_resource_class = options.get("resource")
        format_name = options.get("format")
        encoding = options.get("encoding")

        if interactive:
            message = "Are you sure you want to import the data? [yes/no]: "
            if input(message) != "yes":
                raise CommandError("Import cancelled.")

        resource = get_resource_class(model_or_resource_class)()
        format_class = get_format_class(format_name, file_name, encoding)
        # read raw bytes; the format decodes text using the configured encoding
        if file_name == "-":
            data = sys.stdin.buffer.read()
        else:
            with open(file_name, "rb") as file:
                data = file.read()

        dataset = format_class.create_dataset(data)

        result = resource.import_data(
            dataset,
            dry_run=dry_run,
            raise_errors=raise_errors,
            rollback_on_validation_errors=True,
        )

        if dry_run:
            self.stderr.write(
                self.style.NOTICE(
                    "You have activated the --dry-run option"
                    " so no data will be modified."
                )
            )

        has_errors = result.has_errors()
        has_validation_errors = result.has_validation_errors()

        if has_errors:
            self.stderr.write(self.style.ERROR("Import errors!"))
            for error in result.base_errors:
                self.stderr.write(repr(error.error), self.style.ERROR)
            for line, errors in result.row_errors():
                for error in errors:
                    self.stderr.write(
                        self.style.ERROR(f"Line number: {line} - {repr(error.error)}")
                    )
        if has_validation_errors:
            self.stderr.write(self.style.ERROR("Import validation errors!"))
            for invalid_row in result.invalid_rows:
                for field, messages in invalid_row.error_dict.items():
                    self.stderr.write(
                        self.style.ERROR(
                            f"Line number: {invalid_row.number} - "
                            f"{field}: {'; '.join(messages)}"
                        )
                    )
        if has_errors or has_validation_errors:
            if not dry_run and not self._uses_transactions(resource):
                # result.totals counts rows by import type, not rows written:
                # with use_bulk, rows are counted when they are queued, even if
                # the bulk write fails later, so the totals are an upper bound
                self.stderr.write(
                    self.style.WARNING(
                        "Transactions are disabled, so the import was not rolled "
                        "back and some rows may have been saved (up to {} new, "
                        "{} updated and {} deleted {}). Check which rows were "
                        "saved before running the import again.".format(
                            result.totals[RowResult.IMPORT_TYPE_NEW],
                            result.totals[RowResult.IMPORT_TYPE_UPDATE],
                            result.totals[RowResult.IMPORT_TYPE_DELETE],
                            resource._meta.model._meta.verbose_name_plural,
                        )
                    )
                )
            sys.exit(1)

        success_message = (
            "Import finished: {} new, {} updated, {} deleted and {} skipped {}."
        ).format(
            result.totals[RowResult.IMPORT_TYPE_NEW],
            result.totals[RowResult.IMPORT_TYPE_UPDATE],
            result.totals[RowResult.IMPORT_TYPE_DELETE],
            result.totals[RowResult.IMPORT_TYPE_SKIP],
            resource._meta.model._meta.verbose_name_plural,
        )
        self.stderr.write(self.style.NOTICE(success_message))

    @staticmethod
    def _uses_transactions(resource):
        connection = connections[resource.get_db_connection_name()]
        supports_transactions = getattr(
            connection.features, "supports_transactions", False
        )
        return bool(resource.get_use_transactions() and supports_transactions)
