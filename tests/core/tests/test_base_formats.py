import datetime
import os
import tempfile
import unittest
from decimal import Decimal
from io import BytesIO
from unittest import mock

import openpyxl
import tablib
import xlwt
from django.test import TestCase, override_settings
from django.utils.encoding import force_str
from tablib.core import UnsupportedFormat

from import_export.formats import base_formats
from import_export.widgets import NumberWidget


class FormatTest(TestCase):
    def setUp(self):
        self.format = base_formats.Format()

    @mock.patch(
        "import_export.formats.base_formats.HTML.get_format", side_effect=ImportError
    )
    def test_format_non_available1(self, mocked):
        self.assertFalse(base_formats.HTML.is_available())

    @mock.patch(
        "import_export.formats.base_formats.HTML.get_format",
        side_effect=UnsupportedFormat,
    )
    def test_format_non_available2(self, mocked):
        self.assertFalse(base_formats.HTML.is_available())

    def test_format_available(self):
        self.assertTrue(base_formats.CSV.is_available())

    def test_format_available_when_tablib_registry_empty(self):
        # Regression test for issue 2210.  With tablib 3.10+ on Python 3.15+,
        # `tablib.core` is a lazy module, so the builtin formats may not have
        # been registered when the first `is_available()` check runs.
        with mock.patch.dict(tablib.formats.registry._formats, clear=True):
            self.assertTrue(base_formats.CSV.is_available())
            self.assertIn("csv", tablib.formats.registry._formats)

    def test_get_title(self):
        self.assertEqual(
            "<class 'import_export.formats.base_formats.Format'>",
            str(self.format.get_title()),
        )

    def test_create_dataset_NotImplementedError(self):
        with self.assertRaises(NotImplementedError):
            self.format.create_dataset(None)

    def test_export_data_NotImplementedError(self):
        with self.assertRaises(NotImplementedError):
            self.format.export_data(None)

    def test_get_extension(self):
        self.assertEqual("", self.format.get_extension())

    def test_get_extensions(self):
        self.assertEqual((), self.format.get_extensions())

    def test_get_extensions_with_extension(self):
        class MyFormat(base_formats.Format):
            def get_extension(self):
                return "foo"

        self.assertEqual(("foo",), MyFormat().get_extensions())

    def test_get_content_type(self):
        self.assertEqual("application/octet-stream", self.format.get_content_type())

    def test_is_available_default(self):
        self.assertTrue(self.format.is_available())

    def test_can_import_default(self):
        self.assertFalse(self.format.can_import())

    def test_can_export_default(self):
        self.assertFalse(self.format.can_export())


class TablibFormatTest(TestCase):
    def setUp(self):
        self.format = base_formats.TablibFormat()

    def test_get_format_for_undefined_TABLIB_MODULE_raises_AttributeError(self):
        with self.assertRaises(AttributeError):
            self.format.get_format()


@override_settings(IMPORT_EXPORT_ESCAPE_FORMULAE_ON_EXPORT=True)
class EscapeFormulaeTest(TestCase):
    # GHSA-3xfc-h2wf-gp5p

    def _dataset(self, *values):
        dataset = tablib.Dataset(headers=["value"])
        for value in values:
            dataset.append([value])
        return dataset

    def _export(self, *values):
        dataset = self._dataset(*values)
        base_formats.CSV().export_data(dataset)
        return dataset["value"]

    def test_formula_prefixes_are_escaped(self):
        values = [
            "=2+2",
            "==2+2",
            "+2+2",
            "-2+2",
            "@SUM(1+1)",
            "=cmd|' /C calc'!A0",
            "\uff1d2+2",
            "\uff0b2+2",
            "\uff0d2+2",
            "\uff20SUM(1+1)",
        ]
        self.assertEqual(["'" + v for v in values], self._export(*values))

    def test_whitespace_prefixed_formulae_are_escaped(self):
        values = ["\t=2+2", " =2+2", "\r=2+2", "\n=2+2", " \t +2+2", "\xa0-2+2"]
        self.assertEqual(["'" + v for v in values], self._export(*values))

    def test_strings_which_are_not_formulae_are_unchanged(self):
        values = ["hello", "", "  ", "a=b", "1+1", "user@example.com", "'=2+2"]
        self.assertEqual(values, self._export(*values))

    def test_signed_numeric_strings_are_unchanged(self):
        values = [
            "-5",
            "+5",
            "-1.5",
            "-1,234.56",
            "-1.234,56",
            "-1\xa0234,56",
            "-1e3",
            "+1.5E-10",
            " -5 ",
        ]
        self.assertEqual(values, self._export(*values))

    def test_signed_strings_which_are_not_numbers_are_escaped(self):
        values = ["-", "+", "-5+A1", "-1e3+A1", "+44 20 7946 0000 x1", "-A1", "-.,"]
        self.assertEqual(["'" + v for v in values], self._export(*values))

    def test_non_string_values_are_unchanged(self):
        values = [
            None,
            True,
            5,
            -5,
            -1.5,
            Decimal("-1.5"),
            datetime.date(2026, 1, 2),
            datetime.datetime(2026, 1, 2, 3, 4, 5),
            datetime.time(3, 4, 5),
            datetime.timedelta(days=-1),
        ]
        exported = self._export(*values)
        self.assertEqual(values, exported)
        self.assertEqual([type(v) for v in values], [type(v) for v in exported])

    def test_object_is_escaped_using_its_string_value(self):
        class Obj:
            def __init__(self, s):
                self.s = s

            def __str__(self):
                return self.s

        self.assertEqual(["'=2+2", "safe"], self._export(Obj("=2+2"), Obj("safe")))

    def test_row_order_and_headers_are_retained(self):
        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append([1, "=a"])
        dataset.append([2, "b"])
        dataset.append([3, "+c"])
        base_formats.CSV().export_data(dataset)
        self.assertEqual(["id", "name"], dataset.headers)
        self.assertEqual([(1, "'=a"), (2, "b"), (3, "'+c")], dataset[:])

    def test_csv(self):
        data = base_formats.CSV().export_data(self._dataset("==2+2", "-2+2", "-5"))
        self.assertEqual("value\r\n'==2+2\r\n'-2+2\r\n-5\r\n", data)

    def test_tsv(self):
        data = base_formats.TSV().export_data(self._dataset("\t=2+2", "@SUM(1+1)"))
        self.assertEqual("value\r\n\"'\t=2+2\"\r\n'@SUM(1+1)\r\n", data)

    def test_xlsx_has_no_formula_cells(self):
        data = base_formats.XLSX().export_data(
            self._dataset("=2+2", "==2+2", None, "+2+2", -5)
        )
        cells = [c for (c,) in openpyxl.load_workbook(BytesIO(data)).active][1:]
        self.assertEqual(
            ["'=2+2", "'==2+2", None, "'+2+2", -5], [c.value for c in cells]
        )
        self.assertNotIn("f", [c.data_type for c in cells])

    @override_settings(IMPORT_EXPORT_ESCAPE_FORMULAE_ON_EXPORT=False)
    def test_not_escaped_when_setting_disabled(self):
        self.assertEqual(["=2+2", "+2+2"], self._export("=2+2", "+2+2"))


class XLSTest(TestCase):
    def setUp(self):
        self.format = base_formats.XLS()

    def test_binary_format(self):
        self.assertTrue(self.format.is_binary())

    def test_import(self):
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books.xls"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            self.format.create_dataset(in_stream.read())

    def test_import_empty_sheet(self):
        wb = xlwt.Workbook()
        wb.add_sheet("Sheet1")
        xls_data = BytesIO()
        wb.save(xls_data)
        dataset = self.format.create_dataset(xls_data.getvalue())
        self.assertIsNone(dataset.headers)
        self.assertEqual(len(dataset), 0)

    def _read_cell(self, write_cell, dates_1904=False):
        """Return the value read from the cell which ``write_cell`` writes to a row."""
        wb = xlwt.Workbook()
        wb.dates_1904 = dates_1904
        ws = wb.add_sheet("Sheet1")
        ws.write(0, 0, "header")
        write_cell(ws.row(1))
        xls_data = BytesIO()
        wb.save(xls_data)
        return self.format.create_dataset(xls_data.getvalue())[0][0]

    def test_import_date_cells(self):
        values = [
            (datetime.datetime(2024, 5, 17), "YYYY-MM-DD"),
            (datetime.datetime(2024, 5, 17, 13, 45, 10), "YYYY-MM-DD hh:mm:ss"),
        ]
        for dates_1904 in (False, True):
            for value, num_format in values:
                with self.subTest(value=value, dates_1904=dates_1904):
                    style = xlwt.easyxf(num_format_str=num_format)
                    self.assertEqual(
                        value,
                        self._read_cell(
                            lambda row: row.write(0, value, style), dates_1904
                        ),
                    )

    def test_import_time_cells(self):
        style = xlwt.easyxf(num_format_str="hh:mm:ss")
        for value in (datetime.time(13, 45, 10), datetime.time(0, 0)):
            with self.subTest(value=value):
                self.assertEqual(
                    datetime.datetime.combine(datetime.date(1899, 12, 31), value),
                    self._read_cell(lambda row: row.write(0, value, style)),
                )

    def test_import_error_cells(self):
        errors = {7: "#DIV/0!", 15: "#VALUE!", 23: "#REF!", 42: "#N/A"}
        for code, text in errors.items():
            with self.subTest(code=code):
                self.assertEqual(
                    text, self._read_cell(lambda row: row.set_cell_error(0, code))
                )


class XLSXTest(TestCase):
    def setUp(self):
        self.format = base_formats.XLSX()
        self.filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books.xlsx"
        )

    def test_binary_format(self):
        self.assertTrue(self.format.is_binary())

    def test_import(self):
        with open(self.filename, self.format.get_read_mode()) as in_stream:
            dataset = self.format.create_dataset(in_stream.read())
        result = dataset.dict
        self.assertEqual(1, len(result))
        row = result.pop()
        self.assertEqual(1, row["id"])
        self.assertEqual("Some book", row["name"])
        self.assertEqual("test@example.com", row["author_email"])
        self.assertEqual(4, row["price"])

    @mock.patch("openpyxl.load_workbook")
    def test_that_load_workbook_called_with_required_args(self, mock_load_workbook):
        self.format.create_dataset(b"abc")
        mock_load_workbook.assert_called_with(
            unittest.mock.ANY, read_only=True, data_only=True
        )

    @override_settings(IMPORT_EXPORT_IMPORT_IGNORE_BLANK_LINES=False)
    def test_xlsx_create_dataset__empty_rows(self):
        """Default situation without the flag: do not ignore the empty rows for
        backwards compatibility.
        """
        rows_before = 3
        empty_rows = 5
        rows_after = 2

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Header1", "Header2", "Header3"])

        for _ in range(rows_before):
            ws.append(["Data1", "Data2", "Data3"])

        for _ in range(empty_rows):
            ws.append([None, None, None])

        for _ in range(rows_after):
            ws.append(["Data1", "Data2", "Data3"])

        xlsx_data = BytesIO()
        wb.save(xlsx_data)
        xlsx_data.seek(0)

        dataset = self.format.create_dataset(xlsx_data.getvalue())
        assert len(dataset) == rows_before + empty_rows + rows_after  # With empty rows

    @override_settings(IMPORT_EXPORT_IMPORT_IGNORE_BLANK_LINES=True)
    def test_xlsx_create_dataset__ignore_empty_rows(self):
        """Ensure that empty rows are not added to the dataset."""
        rows_before = 3
        empty_rows = 5
        rows_after = 2

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Header1", "Header2", "Header3"])

        for _ in range(rows_before):
            ws.append(["Data1", "Data2", "Data3"])

        for _ in range(empty_rows):
            ws.append([None, None, None])

        for _ in range(rows_after):
            ws.append(["Data1", "Data2", "Data3"])

        xlsx_data = BytesIO()
        wb.save(xlsx_data)
        xlsx_data.seek(0)

        dataset = self.format.create_dataset(xlsx_data.getvalue())
        assert len(dataset) == rows_before + rows_after  # Without empty rows

    @override_settings(IMPORT_EXPORT_IMPORT_IGNORE_BLANK_LINES=False)
    def test_xlsx_create_dataset__empty_sheet(self):
        wb = openpyxl.Workbook()
        xlsx_data = BytesIO()
        wb.save(xlsx_data)
        dataset = self.format.create_dataset(xlsx_data.getvalue())
        self.assertIsNone(dataset.headers)
        self.assertEqual(len(dataset), 0)

    @override_settings(IMPORT_EXPORT_IMPORT_IGNORE_BLANK_LINES=True)
    def test_xlsx_create_dataset__empty_sheet_ignore_blank_lines(self):
        wb = openpyxl.Workbook()
        xlsx_data = BytesIO()
        wb.save(xlsx_data)
        dataset = self.format.create_dataset(xlsx_data.getvalue())
        self.assertIsNone(dataset.headers)
        self.assertEqual(len(dataset), 0)


class ODSTest(TestCase):
    def setUp(self):
        self.format = base_formats.ODS()

    def test_binary_format(self):
        self.assertTrue(self.format.is_binary())

    def test_import(self):
        # .ods is a binary (zip-based) format, so it must be read using the
        # format's own (binary) read mode. Reading it in text mode -- as
        # happened when ODS was misclassified as a text format -- corrupts the
        # bytes and raises UnicodeDecodeError.
        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append((1, "Some book"))
        payload = self.format.export_data(dataset)

        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(payload)
            path = f.name
        try:
            with open(path, self.format.get_read_mode()) as in_stream:
                result = self.format.create_dataset(in_stream.read())
        finally:
            os.remove(path)

        self.assertEqual(1, len(result))
        row = result.dict.pop()
        self.assertEqual(1, row["id"])
        self.assertEqual("Some book", row["name"])


class CSVTest(TestCase):
    def setUp(self):
        self.format = base_formats.CSV()
        self.dataset = tablib.Dataset(headers=["id", "username"])
        self.dataset.append(("1", "x"))

    def test_import_dos(self):
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-dos.csv"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            actual = in_stream.read()
        expected = "id,name,author_email\n1,Some book,test@example.com\n"
        self.assertEqual(actual, expected)

    def test_import_mac(self):
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-mac.csv"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            actual = in_stream.read()
        expected = "id,name,author_email\n1,Some book,test@example.com\n"
        self.assertEqual(actual, expected)

    def test_import_unicode(self):
        # importing csv UnicodeEncodeError 347
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-unicode.csv"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            data = force_str(in_stream.read())
        base_formats.CSV().create_dataset(data)

    def test_export_data(self):
        res = self.format.export_data(self.dataset)
        self.assertEqual("id,username\r\n1,x\r\n", res)

    def test_get_extension(self):
        self.assertEqual("csv", self.format.get_extension())

    def test_get_extensions(self):
        self.assertIn("csv", self.format.get_extensions())

    def test_get_extensions_includes_overridden_extension(self):
        class SubclassedCSV(base_formats.CSV):
            def get_extension(self):
                return "psv"

        extensions = SubclassedCSV().get_extensions()
        self.assertIn("psv", extensions)
        self.assertIn("csv", extensions)

    def test_content_type(self):
        self.assertEqual("text/csv", self.format.get_content_type())

    def test_can_import(self):
        self.assertTrue(self.format.can_import())

    def test_can_export(self):
        self.assertTrue(self.format.can_export())


class TSVTest(TestCase):
    def setUp(self):
        self.format = base_formats.TSV()

    def test_import_mac(self):
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-mac.tsv"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            actual = in_stream.read()
        expected = "id\tname\tauthor_email\n1\tSome book\ttest@example.com\n"
        self.assertEqual(actual, expected)

    def test_import_unicode(self):
        # importing tsv UnicodeEncodeError
        filename = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books-unicode.tsv"
        )
        with open(filename, self.format.get_read_mode()) as in_stream:
            data = force_str(in_stream.read())
        base_formats.TSV().create_dataset(data)


class TextFormatTest(TestCase):
    def setUp(self):
        self.format = base_formats.TextFormat()

    def test_create_dataset_decodes_bytes_when_encoding_is_none(self):
        # issue 2006: bytes must still be decoded when no encoding is configured
        csv_format = base_formats.CSV(encoding=None)
        dataset = csv_format.create_dataset(b"id,name\n1,Caf\xc3\xa9\n")
        self.assertEqual(["id", "name"], dataset.headers)
        self.assertEqual(("1", "Caf\u00e9"), dataset[0])

    def test_create_dataset_ignores_bom_when_encoding_is_none(self):
        dataset = base_formats.CSV().create_dataset(b"\xef\xbb\xbfid,name\n1,Book\n")
        self.assertEqual(["id", "name"], dataset.headers)

    def test_create_dataset_ignores_bom_when_encoding_is_utf8(self):
        for encoding in ("utf-8", "UTF-8", "utf8", "utf_8"):
            with self.subTest(encoding=encoding):
                dataset = base_formats.CSV(encoding=encoding).create_dataset(
                    b"\xef\xbb\xbfid,name\n1,Book\n"
                )
                self.assertEqual(["id", "name"], dataset.headers)

    def test_get_read_mode(self):
        self.assertEqual("r", self.format.get_read_mode())

    def test_is_binary(self):
        self.assertFalse(self.format.is_binary())


class HTMLFormatTest(TestCase):
    def setUp(self):
        self.format = base_formats.HTML()
        self.dataset = tablib.Dataset(headers=["id", "username", "name"])
        self.dataset.append((1, "good_user", "John Doe"))
        self.dataset.append(
            (
                "2",
                "evil_user",
                '<script>alert("I want to steal your credit card data")</script>',
            )
        )

    def test_export_html_escape(self):
        res = self.format.export_data(self.dataset)
        self.assertIn(
            (
                "<tr><td>1</td>"
                "<td>good_user</td>"
                "<td>John Doe</td></tr>"
                "<tr><td>2</td>"
                "<td>evil_user</td>"
                '<td>&lt;script&gt;alert("I want to steal your credit card data")'
                "&lt;/script&gt;</td></tr>"
            ),
            res,
        )


class YAMLFormatTest(TestCase):
    def test_numeric_widget_export(self):
        dataset = tablib.Dataset(headers=["id", "username"])
        dataset.append((NumberWidget().render(1), "x"))
        res = base_formats.YAML().export_data(dataset)
        self.assertEqual("- {id: '1', username: x}\n", res)


class GetDefaultFormatsTest(TestCase):
    def setUp(self):
        base_formats.get_default_formats.cache_clear()

    def tearDown(self):
        base_formats.get_default_formats.cache_clear()

    def test_get_default_formats_returns_available_formats(self):
        """Without IMPORT_EXPORT_FORMATS setting, returns all available formats."""
        result = base_formats.get_default_formats()
        self.assertIn(base_formats.CSV, result)
        self.assertIn(base_formats.JSON, result)

    @override_settings(IMPORT_EXPORT_FORMATS=[base_formats.CSV, base_formats.JSON])
    def test_get_default_formats_respects_setting(self):
        """With IMPORT_EXPORT_FORMATS set, returns only those formats."""
        result = base_formats.get_default_formats()
        self.assertEqual(result, [base_formats.CSV, base_formats.JSON])

    @override_settings(IMPORT_EXPORT_FORMATS=[])
    def test_get_default_formats_empty_setting(self):
        """With IMPORT_EXPORT_FORMATS=[], returns empty list."""
        result = base_formats.get_default_formats()
        self.assertEqual(result, [])


class GetBinaryFormatsTest(TestCase):
    def setUp(self):
        base_formats.get_binary_formats.cache_clear()
        base_formats.get_default_formats.cache_clear()

    def tearDown(self):
        base_formats.get_binary_formats.cache_clear()
        base_formats.get_default_formats.cache_clear()

    def test_get_binary_formats_returns_binary_formats(self):
        """Returns only binary-capable formats from default formats."""
        result = base_formats.get_binary_formats()
        self.assertIn(base_formats.XLSX, result)
        self.assertNotIn(base_formats.CSV, result)

    @override_settings(IMPORT_EXPORT_FORMATS=[base_formats.CSV])
    def test_get_binary_formats_respects_setting(self):
        """With only CSV enabled, no binary formats returned."""
        result = base_formats.get_binary_formats()
        self.assertEqual(result, [])

    @override_settings(IMPORT_EXPORT_FORMATS=[base_formats.XLSX])
    def test_get_binary_formats_with_xlsx_only(self):
        """With only XLSX enabled, returns [XLSX]."""
        result = base_formats.get_binary_formats()
        self.assertEqual(result, [base_formats.XLSX])
