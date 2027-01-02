import os
import tempfile
from contextlib import contextmanager
from io import BytesIO, StringIO, TextIOWrapper
from unittest import mock
from unittest.mock import patch

import tablib
from core.models import Book, Category
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from import_export.formats.base_formats import XLSX
from import_export.resources import ModelResource, modelresource_factory

CSV_CONTENT = """\
id,name,author,author_email,imported,published,published_time,price,added,categories
1,Some book updat,,test@example.com,0,,,10.50,,1
"""

CSV_CONTENT_WITH_ERRORS = """\
id,name,author,author_email,imported,published,published_time,price,added,categories
Some book updat,,test@example.com,0,,,10.50,,1
"""


CSV_CONTENT_WITH_VALIDATION_ERRORS = """\
name,published
Valid book,2026-01-02
Invalid book,not-a-date
"""

CSV_CONTENT_WITH_ERRORS_AND_VALIDATION_ERRORS = """\
id,name,published
,Invalid book,not-a-date
xx,Book with a bad id,2026-01-02
"""


class BookResourceWithError(ModelResource):
    def before_import(self, *args, **kwargs):
        raise Exception("Import base errors")

    class Meta:
        model = Book


class BookResourceHideSkipped(ModelResource):
    class Meta:
        model = Book
        fields = ("id", "name", "price")
        skip_unchanged = True
        report_skipped = False


CSV_CONTENT_WITH_DUPLICATE_CATEGORY = """\
name
Category 1
Category 2
Category 1
"""


class CategoryBulkResource(ModelResource):
    class Meta:
        model = Category
        fields = ("name",)
        import_id_fields = ()
        use_bulk = True
        use_transactions = False


@contextmanager
def temporary_csv(content):
    # the file is closed before it is used, because Windows does not allow an
    # open NamedTemporaryFile to be opened again by the import command
    with tempfile.TemporaryDirectory() as directory:
        file_name = os.path.join(directory, "import.csv")
        with open(file_name, "w") as csv_file:
            csv_file.write(content)
        yield file_name


class ImportCommandTest(TestCase):
    def setUp(self):
        self.out = StringIO()
        self.err = StringIO()

    def test_import_command_with_csv(self):
        with temporary_csv(CSV_CONTENT) as file_name:
            call_command(
                "import",
                "core.Book",
                file_name,
                stdout=self.out,
                stderr=self.err,
                interactive=False,
            )

        self.assertEqual(Book.objects.count(), 1)

    def test_import_command_with_encoding(self):
        # issue 2006: --encoding must be used to decode the input file
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-ISO-8859-1.csv"
        )
        call_command(
            "import",
            "core.Book",
            filename,
            stdout=self.out,
            stderr=self.err,
            format="CSV",
            encoding="ISO-8859-1",
            interactive=False,
        )

        self.assertEqual("Merci \u00e0 toi", Book.objects.get().name)

    def test_import_command_with_utf8_bom_updates_existing_row(self):
        # Excel writes a byte order mark when saving as "CSV UTF-8"
        book = Book.objects.create(name="Old name")
        content = f"id,name\n{book.pk},New name\n"
        with tempfile.TemporaryDirectory() as directory:
            file_name = os.path.join(directory, "import.csv")
            with open(file_name, "w", encoding="utf-8-sig") as csv_file:
                csv_file.write(content)
            call_command(
                "import",
                "core.Book",
                file_name,
                stdout=self.out,
                stderr=self.err,
                interactive=False,
            )

        self.assertEqual("New name", Book.objects.get().name)

    def test_import_command_with_utf8_bom_and_explicit_encoding(self):
        book = Book.objects.create(name="Old name")
        content = f"id,name\n{book.pk},New name\n"
        with tempfile.TemporaryDirectory() as directory:
            file_name = os.path.join(directory, "import.csv")
            with open(file_name, "w", encoding="utf-8-sig") as csv_file:
                csv_file.write(content)
            call_command(
                "import",
                "core.Book",
                file_name,
                encoding="utf-8",
                stdout=self.out,
                stderr=self.err,
                interactive=False,
            )

        self.assertEqual("New name", Book.objects.get().name)

    @patch("sys.stdin", new_callable=lambda: TextIOWrapper(BytesIO()))
    def test_import_command_with_stdin(self, mock_stdin):
        mock_stdin.write(CSV_CONTENT)
        mock_stdin.seek(0)

        call_command(
            "import",
            "core.Book",
            "-",
            stdout=self.out,
            stderr=self.err,
            format="CSV",
            interactive=False,
        )

        self.assertEqual(Book.objects.count(), 1)

    @patch("sys.stdin", new_callable=lambda: TextIOWrapper(BytesIO()))
    def test_import_command_with_stdin_binary_format(self, mock_stdin):
        # create binary export data
        resource = modelresource_factory(Book)()
        data = resource.export()
        export_data = XLSX().export_data(data)
        mock_stdin.buffer.write(export_data)
        mock_stdin.seek(0)

        call_command(
            "import",
            "core.Book",
            "-",
            stdout=self.out,
            stderr=self.err,
            format="XLSX",
            interactive=False,
        )

    @mock.patch(
        "import_export.command_utils.mimetypes.guess_type",
        return_value=(None, None),
    )
    def test_import_command_detects_format_from_extension(self, mocked):
        # ".yaml" is not in mimetypes, so the format is detected by extension
        dataset = tablib.Dataset().load(CSV_CONTENT, format="csv")
        with tempfile.NamedTemporaryFile(mode="w+", suffix=".yaml") as tmp_yaml:
            tmp_yaml.write(dataset.export("yaml"))
            tmp_yaml.seek(0)
            call_command(
                "import",
                "core.Book",
                tmp_yaml.name,
                stdout=self.out,
                stderr=self.err,
                interactive=False,
            )

        self.assertEqual(Book.objects.count(), 1)

    def test_import_command_dry_run(self):
        with temporary_csv(CSV_CONTENT) as file_name:
            call_command(
                "import",
                "core.Book",
                file_name,
                stdout=self.out,
                stderr=self.err,
                dry_run=True,
                interactive=False,
            )

        self.assertEqual(Book.objects.count(), 0)

    def test_import_command_errors(self):
        with temporary_csv(CSV_CONTENT_WITH_ERRORS) as file_name:
            with self.assertRaises(SystemExit):
                call_command(
                    "import",
                    "core.Book",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        assert "Import errors!" in self.err.getvalue()
        self.assertEqual(Book.objects.count(), 0)

    def test_import_command_validation_errors(self):
        # issue 2244: rows rejected by field validation must not be reported
        # as a successful import, and the valid rows must be rolled back
        with temporary_csv(CSV_CONTENT_WITH_VALIDATION_ERRORS) as file_name:
            with self.assertRaises(SystemExit) as cm:
                call_command(
                    "import",
                    "core.Book",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        self.assertEqual(cm.exception.code, 1)
        err = self.err.getvalue()
        self.assertIn("Import validation errors!", err)
        self.assertIn("Line number: 2 - published:", err)
        self.assertNotIn("Import finished", err)
        self.assertEqual(Book.objects.count(), 0)

    def test_import_command_errors_and_validation_errors(self):
        # rows with errors must not hide the rows which failed validation
        with temporary_csv(CSV_CONTENT_WITH_ERRORS_AND_VALIDATION_ERRORS) as file_name:
            with self.assertRaises(SystemExit) as cm:
                call_command(
                    "import",
                    "core.Book",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        self.assertEqual(cm.exception.code, 1)
        err = self.err.getvalue()
        self.assertIn("Import errors!", err)
        self.assertIn("Line number: 2 - ", err)
        self.assertIn("Import validation errors!", err)
        self.assertIn("Line number: 1 - published:", err)

    def test_import_command_error_line_number_with_hidden_skipped_rows(self):
        # rows hidden by report_skipped=False must still count towards the
        # line number
        Book.objects.create(id=1, name="Book 1")
        Book.objects.create(id=2, name="Book 2")
        content = "id,name,price\n1,Book 1,\n2,Book 2,\n3,Book 3,abc\n"
        with temporary_csv(content) as file_name:
            with self.assertRaises(SystemExit):
                call_command(
                    "import",
                    "core.tests.test_command_import.BookResourceHideSkipped",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        self.assertIn("Line number: 3 - ", self.err.getvalue())

    @override_settings(IMPORT_EXPORT_USE_TRANSACTIONS=False)
    def test_import_command_validation_errors_without_transactions(self):
        # without a transaction the valid rows stay saved, so say so
        with temporary_csv(CSV_CONTENT_WITH_VALIDATION_ERRORS) as file_name:
            with self.assertRaises(SystemExit) as cm:
                call_command(
                    "import",
                    "core.Book",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        self.assertEqual(cm.exception.code, 1)
        err = self.err.getvalue()
        self.assertIn("Line number: 2 - published:", err)
        self.assertIn("the import was not rolled back", err)
        self.assertIn("some rows may have been saved", err)
        self.assertEqual(Book.objects.count(), 1)

    def test_import_command_bulk_errors_without_transactions(self):
        # with use_bulk, rows are counted when they are queued, so a failed
        # bulk_create() leaves totals for rows which were never saved
        with temporary_csv(CSV_CONTENT_WITH_DUPLICATE_CATEGORY) as file_name:
            with self.assertRaises(SystemExit) as cm:
                call_command(
                    "import",
                    "core.tests.test_command_import.CategoryBulkResource",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

        self.assertEqual(cm.exception.code, 1)
        err = self.err.getvalue()
        self.assertIn("IntegrityError", err)
        self.assertIn("the import was not rolled back", err)
        self.assertIn("some rows may have been saved", err)
        self.assertNotIn("3 new", err)

    def test_import_command_with_base_errors(self):
        with temporary_csv(CSV_CONTENT) as file_name:
            with self.assertRaises(SystemExit):
                call_command(
                    "import",
                    "core.tests.test_command_import.BookResourceWithError",
                    file_name,
                    stdout=self.out,
                    stderr=self.err,
                    interactive=False,
                )

            assert "Import base errors" in self.err.getvalue()
            self.assertEqual(Book.objects.count(), 0)

    def test_import_command_interactive(self):
        with mock.patch("builtins.input", side_effect=lambda msg: "no"):
            with temporary_csv(CSV_CONTENT) as file_name:
                with self.assertRaises(CommandError) as e:
                    call_command(
                        "import",
                        "core.Book",
                        file_name,
                        stdout=self.out,
                        stderr=self.err,
                    )
                    assert e.exception.args[0] == "Import cancelled."

        self.assertEqual(Book.objects.count(), 0)
