from pathlib import Path
from unittest import mock
from unittest.mock import patch

from core.admin import BookResource
from core.models import Book
from django.core.management import CommandError
from django.test import TestCase, override_settings

from import_export.command_utils import (
    get_default_format_names,
    get_format_class,
    get_resource_class,
)
from import_export.formats import base_formats


class UnavailableFormat(base_formats.Format):
    """A format whose optional dependency is not installed."""

    CONTENT_TYPE = "application/x-unavailable"

    @classmethod
    def is_available(cls):
        return False

    def get_extensions(self):
        raise ImportError("missing optional dependency")


class NoExtensionsFormat(base_formats.Format):
    """A format which is available but cannot report its extensions."""

    CONTENT_TYPE = "application/x-no-extensions"

    def get_extensions(self):
        return self.get_format().extensions


class PipeCSV(base_formats.CSV):
    """A format which adds its own extension to the tablib ones."""

    def get_extension(self):
        return "psv"


class GetResourceClassTest(TestCase):
    def test_load_by_model(self):
        resource_class = get_resource_class("core.Book")
        self.assertIsNotNone(resource_class)
        self.assertEqual(resource_class.Meta.model, Book)

    def test_load_by_resource(self):
        resource_class = get_resource_class("core.admin.BookResource")
        self.assertEqual(resource_class, BookResource)

    def test_invalid_name(self):
        invalid_name = "invalid.model"
        with self.assertRaises(CommandError) as context:
            get_resource_class(invalid_name)
        self.assertEqual(
            str(context.exception),
            f"Cannot import '{invalid_name}' as a resource class or model.",
        )


class GetFormatClassTest(TestCase):
    def test_load_by_format_name(self):
        format_class = get_format_class("CSV", None)
        self.assertIsInstance(format_class, base_formats.CSV)

    def test_load_by_full_format_path(self):
        format_class = get_format_class("import_export.formats.base_formats.CSV", None)
        self.assertIsInstance(format_class, base_formats.CSV)

    def test_invalid_format_name(self):
        invalid_format = "EXCEL"
        with self.assertRaises(CommandError) as context:
            get_format_class(invalid_format, None)
        self.assertIn(
            "Cannot import 'EXCEL' or 'import_export.formats.base_formats.EXCEL'",
            str(context.exception),
        )

    def test_load_by_file_name_with_known_mime_type(self):
        format_class = get_format_class(None, "test.csv")
        self.assertIsInstance(format_class, base_formats.CSV)

    @patch(
        "import_export.command_utils.mimetypes.guess_type",
        return_value=("application/vnd.ms-excel", None),
    )
    def test_load_by_csv_file_name_registered_as_excel(self, mock_guess_type):
        # Excel registers ".csv" as "application/vnd.ms-excel" on Windows
        for file_name in ("test.csv", "TEST.CSV", Path("test.csv")):
            with self.subTest(file_name=file_name):
                format_class = get_format_class(None, file_name)
                self.assertIsInstance(format_class, base_formats.CSV)

    def test_load_by_xls_file_name(self):
        format_class = get_format_class(None, "test.xls")
        self.assertIsInstance(format_class, base_formats.XLS)

    def test_load_by_file_name_with_unknown_mime_type(self):
        with self.assertRaises(CommandError) as context:
            get_format_class(None, "test.unknown")
        self.assertIn(
            "Cannot determine MIME type for 'test.unknown'", str(context.exception)
        )

    def test_load_by_file_name_with_no_mime_mapping(self):
        with self.assertRaises(CommandError) as context:
            get_format_class(None, "test.pdf")
        self.assertIn(
            "Cannot find format for MIME type 'application/pdf'", str(context.exception)
        )

    @mock.patch(
        "import_export.command_utils.mimetypes.guess_type",
        return_value=(None, None),
    )
    def test_load_by_file_name_with_extension_unknown_to_mimetypes(self, mocked):
        # mimetypes has no entry for ".yaml", but YAML is a supported format
        format_class = get_format_class(None, "test.yaml")
        self.assertIsInstance(format_class, base_formats.YAML)

    @mock.patch(
        "import_export.command_utils.mimetypes.guess_type",
        return_value=(None, None),
    )
    def test_load_by_file_name_with_alternate_extension(self, mocked):
        format_class = get_format_class(None, "test.yml")
        self.assertIsInstance(format_class, base_formats.YAML)

    @mock.patch(
        "import_export.command_utils.mimetypes.guess_type",
        return_value=(None, None),
    )
    def test_load_by_file_name_with_upper_case_extension(self, mocked):
        format_class = get_format_class(None, "test.YAML")
        self.assertIsInstance(format_class, base_formats.YAML)

    def test_load_by_file_name_without_extension(self):
        with self.assertRaises(CommandError) as context:
            get_format_class(None, "books")
        self.assertIn("Cannot determine MIME type", str(context.exception))

    @override_settings(IMPORT_EXPORT_FORMATS=[base_formats.CSV, UnavailableFormat])
    def test_load_by_file_name_ignores_unavailable_formats(self):
        base_formats.get_default_formats.cache_clear()
        self.addCleanup(base_formats.get_default_formats.cache_clear)
        # An unavailable format must not break detection for the others.
        self.assertIsInstance(get_format_class(None, "test.csv"), base_formats.CSV)
        # The extension mapping is built for this one, and must not raise.
        with self.assertRaises(CommandError) as context:
            get_format_class(None, "books.unknown")
        self.assertIn("Cannot determine MIME type", str(context.exception))

    @override_settings(IMPORT_EXPORT_FORMATS=[base_formats.CSV, NoExtensionsFormat])
    def test_load_by_file_name_ignores_formats_without_extensions(self):
        base_formats.get_default_formats.cache_clear()
        self.addCleanup(base_formats.get_default_formats.cache_clear)
        # A format which cannot report its extensions must not break the others.
        self.assertIsInstance(get_format_class(None, "test.csv"), base_formats.CSV)

        with self.assertLogs("import_export.command_utils", level="DEBUG") as logs:
            with self.assertRaises(CommandError) as context:
                get_format_class(None, "books.unknown")
        self.assertIn("Cannot determine MIME type", str(context.exception))
        self.assertIn("Skipping format", "\n".join(logs.output))

    @override_settings(IMPORT_EXPORT_FORMATS=[PipeCSV])
    def test_load_by_file_name_uses_overridden_extension(self):
        base_formats.get_default_formats.cache_clear()
        self.addCleanup(base_formats.get_default_formats.cache_clear)
        self.assertIsInstance(get_format_class(None, "data.psv"), PipeCSV)

    @mock.patch("import_export.command_utils.mimetypes.guess_type")
    def test_load_by_file_name_with_unmapped_mime_type_and_known_extension(
        self, mock_guess_type
    ):
        # a system can map ".yaml" to a type which is not in the format mapping
        mock_guess_type.return_value = ("application/x-yaml", None)
        format_class = get_format_class(None, "test.yaml")
        self.assertIsInstance(format_class, base_formats.YAML)


class GetDefaultFormatNamesTest(TestCase):
    def test_get_default_format_names(self):
        format_names = get_default_format_names()
        self.assertIsInstance(format_names, str)
