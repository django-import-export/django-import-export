# when adding imports, ensure that they are local to the
# correct class for the file format.
# e.g. add openpyxl imports to the XLSXFormat class
# See issue 2004
import datetime
import logging
import numbers
import re
from functools import lru_cache

import tablib
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from tablib.formats import registry

logger = logging.getLogger(__name__)

# Characters which cause a spreadsheet application to evaluate a cell as a
# formula, including the full-width forms of '=', '+', '-' and '@'.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")

# A signed number such as '-5', '+1.5', '-1,234.56' or '-1e3' is not a formula.
_SIGNED_NUMBER_RE = re.compile(r"[-+][\d.,\s']*\d[\d.,\s']*(?:[eE][-+]?\d+)?")

# Cell values of these types cannot hold a formula and are exported unchanged.
_FORMULA_SAFE_TYPES = (
    type(None),
    numbers.Number,
    datetime.date,
    datetime.time,
    datetime.timedelta,
)


def _ensure_tablib_registry():
    """
    Make sure tablib's builtin formats are registered.

    tablib registers its builtin formats as a side effect of importing
    ``tablib.core``.  With tablib 3.10+ on Python 3.15+, ``tablib.core`` is a
    lazy module, so the registry can still be empty when a format is first
    looked up (see issue 2210).

    Fixed upstream in tablib (jazzband/tablib#715) by registering the builtins
    on first use of the registry.  This guard remains for tablib versions
    without that fix (3.10.x) and can be removed once the minimum supported
    tablib version includes it.
    """
    if not registry._formats:
        registry.register_builtins()


class Format:
    def get_title(self):
        return type(self)

    def create_dataset(self, in_stream):
        """
        Create dataset from the given input.

        ``in_stream`` is the raw file content, normally ``bytes``.  Text
        formats are responsible for decoding it using their ``encoding``.
        """
        raise NotImplementedError()

    def export_data(self, dataset, **kwargs):
        """
        Returns format representation for given dataset.
        """
        raise NotImplementedError()

    def is_binary(self):
        """
        Returns if this format is binary.
        """
        return True

    def get_read_mode(self):
        """
        Returns mode for opening files.
        """
        return "rb"

    def get_extension(self):
        """
        Returns extension for this format files.
        """
        return ""

    def get_extensions(self):
        """
        Returns all extensions for this format files.
        """
        extension = self.get_extension()
        return (extension,) if extension else ()

    def get_content_type(self):
        # For content types see
        # https://www.iana.org/assignments/media-types/media-types.xhtml
        return "application/octet-stream"

    @classmethod
    def is_available(cls):
        return True

    def can_import(self):
        return False

    def can_export(self):
        return False


class TablibFormat(Format):
    TABLIB_MODULE = None
    CONTENT_TYPE = "application/octet-stream"

    def __init__(self, encoding=None):
        self.encoding = encoding

    def get_format(self):
        """
        Import and returns tablib module.
        """
        if not self.TABLIB_MODULE:
            raise AttributeError("TABLIB_MODULE must be defined")
        key = self.TABLIB_MODULE.split(".")[-1].replace("_", "")
        _ensure_tablib_registry()
        return registry.get_format(key)

    @classmethod
    def is_available(cls):
        try:
            cls().get_format()
        except (tablib.core.UnsupportedFormat, ImportError):
            return False
        return True

    def get_title(self):
        return self.get_format().title

    def create_dataset(self, in_stream, **kwargs):
        return tablib.import_set(in_stream, format=self.get_title(), **kwargs)

    def export_data(self, dataset, **kwargs):
        if getattr(settings, "IMPORT_EXPORT_ESCAPE_FORMULAE_ON_EXPORT", False) is True:
            self._escape_formulae(dataset)
        return dataset.export(self.get_title(), **kwargs)

    def get_extension(self):
        return self.get_format().extensions[0]

    def get_extensions(self):
        # Include the extension from get_extension() first, so that a subclass
        # which overrides it is still detected from the file name.
        extensions = (self.get_extension(), *self.get_format().extensions)
        return tuple(dict.fromkeys(ext for ext in extensions if ext))

    def get_content_type(self):
        return self.CONTENT_TYPE

    def can_import(self):
        return hasattr(self.get_format(), "import_set")

    def can_export(self):
        return hasattr(self.get_format(), "export_set")

    def _escape_formulae(self, dataset):
        for _row in range(len(dataset)):
            row = dataset.lpop()
            dataset.append([self._escape_formula(cell) for cell in row])

    @staticmethod
    def _escape_formula(value):
        """
        Return ``value`` in a form which a spreadsheet application will not
        evaluate as a formula.

        A string whose first non-whitespace character is one of
        ``FORMULA_PREFIXES`` is prefixed with a single quote, unless it is a
        signed number.  Numbers, dates and ``None`` are returned unchanged.
        """
        if isinstance(value, _FORMULA_SAFE_TYPES):
            return value
        value = str(value)
        stripped = value.strip()
        if stripped.startswith(FORMULA_PREFIXES) and not _SIGNED_NUMBER_RE.fullmatch(
            stripped
        ):
            return "'" + value
        return value


class TextFormat(TablibFormat):
    def create_dataset(self, in_stream, **kwargs):
        """
        Create dataset from the given input.

        If ``in_stream`` is ``bytes`` it is decoded using ``self.encoding``,
        or ``utf-8`` if no encoding is configured.
        Subclasses which override this method should call ``super()`` so that
        the decoding is applied, passing any tablib keyword arguments through,
        e.g. ``super().create_dataset(in_stream, delimiter=";", **kwargs)``.
        """
        if isinstance(in_stream, bytes):
            in_stream = in_stream.decode(self.encoding or "utf-8")
        return super().create_dataset(in_stream, **kwargs)

    def get_read_mode(self):
        return "r"

    def is_binary(self):
        return False


class CSV(TextFormat):
    TABLIB_MODULE = "tablib.formats._csv"
    CONTENT_TYPE = "text/csv"


class JSON(TextFormat):
    TABLIB_MODULE = "tablib.formats._json"
    CONTENT_TYPE = "application/json"


class YAML(TextFormat):
    TABLIB_MODULE = "tablib.formats._yaml"
    # See https://stackoverflow.com/questions/332129/yaml-mime-type
    CONTENT_TYPE = "text/yaml"


class TSV(TextFormat):
    TABLIB_MODULE = "tablib.formats._tsv"
    CONTENT_TYPE = "text/tab-separated-values"


class ODS(TablibFormat):
    TABLIB_MODULE = "tablib.formats._ods"
    CONTENT_TYPE = "application/vnd.oasis.opendocument.spreadsheet"


class HTML(TextFormat):
    TABLIB_MODULE = "tablib.formats._html"
    CONTENT_TYPE = "text/html"


class XLS(TablibFormat):
    TABLIB_MODULE = "tablib.formats._xls"
    CONTENT_TYPE = "application/vnd.ms-excel"

    def create_dataset(self, in_stream):
        """
        Create dataset from first sheet.
        """
        import xlrd

        xls_book = xlrd.open_workbook(file_contents=in_stream)
        dataset = tablib.Dataset()
        sheet = xls_book.sheets()[0]
        if sheet.nrows == 0:
            return dataset

        dataset.headers = sheet.row_values(0)
        for i in range(1, sheet.nrows):
            dataset.append(
                [
                    self._get_cell_value(value, ctype, xls_book.datemode)
                    for value, ctype in zip(sheet.row_values(i), sheet.row_types(i))
                ]
            )
        return dataset

    @staticmethod
    def _get_cell_value(value, ctype, datemode):
        """
        Return the value of a cell, with dates, times and errors as in an XLSX file.

        xlrd returns these as numbers: a serial number for a date or time, and an
        integer code for an error such as ``#N/A``.
        """
        import xlrd

        if ctype == xlrd.XL_CELL_ERROR:
            return xlrd.error_text_from_code.get(value, "#VALUE!")
        if ctype == xlrd.XL_CELL_DATE:
            try:
                date_time = xlrd.xldate.xldate_as_datetime(value, datemode)
            except OverflowError:
                # leave it to the widget to reject the value, so that one bad cell
                # does not prevent the whole file from being read
                return value
            # a serial number below 1 has no date part
            return date_time.time() if 0 <= value < 1 else date_time
        return value


class XLSX(TablibFormat):
    TABLIB_MODULE = "tablib.formats._xlsx"
    CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    def create_dataset(self, in_stream):
        """
        Create dataset from first sheet.
        """
        from io import BytesIO

        import openpyxl

        # 'data_only' means values are read from formula cells, not the formula itself
        xlsx_book = openpyxl.load_workbook(
            BytesIO(in_stream), read_only=True, data_only=True
        )

        dataset = tablib.Dataset()
        sheet = xlsx_book.active

        # obtain generator
        rows = sheet.rows
        first_row = next(rows, None)
        if first_row is None:
            return dataset
        dataset.headers = [cell.value for cell in first_row]

        ignore_blanks = getattr(
            settings, "IMPORT_EXPORT_IMPORT_IGNORE_BLANK_LINES", False
        )
        for row in rows:
            row_values = [cell.value for cell in row]

            if ignore_blanks:
                # do not add empty rows to dataset
                if not all(value is None for value in row_values):
                    dataset.append(row_values)
            else:
                dataset.append(row_values)
        return dataset

    def export_data(self, dataset, **kwargs):
        from openpyxl.utils.exceptions import IllegalCharacterError

        try:
            return super().export_data(dataset, **kwargs)
        except IllegalCharacterError as e:
            if (
                getattr(settings, "IMPORT_EXPORT_ESCAPE_ILLEGAL_CHARS_ON_EXPORT", False)
                is True
            ):
                self._escape_illegal_chars(dataset)
                return super().export_data(dataset, **kwargs)
            logger.exception(e)
            # not raising original error due to reflected xss risk
            raise ValueError(_("export failed due to IllegalCharacterError"))

    def _escape_illegal_chars(self, dataset):
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

        def _do_escape(cell):
            if type(cell) is str:
                cell = ILLEGAL_CHARACTERS_RE.sub("\N{REPLACEMENT CHARACTER}", cell)
            return cell

        for r in dataset:
            row = dataset.lpop()
            row = [_do_escape(cell) for cell in row]
            dataset.append(row)


_ALL_FORMATS = (CSV, XLS, XLSX, TSV, ODS, JSON, YAML, HTML)
_BINARY_FORMAT_TYPES = (XLS, XLSX, ODS)


@lru_cache(maxsize=None)
def get_default_formats():
    """Return the list of available formats, respecting IMPORT_EXPORT_FORMATS setting.

    Results are cached for the lifetime of the process.
    """
    configured = getattr(settings, "IMPORT_EXPORT_FORMATS", None)
    if configured is not None:
        return list(configured)
    return [fmt for fmt in _ALL_FORMATS if fmt.is_available()]


@lru_cache(maxsize=None)
def get_binary_formats():
    """Return the list of binary formats from the default formats.

    Results are cached for the lifetime of the process.
    """
    default = get_default_formats()
    return [fmt for fmt in _BINARY_FORMAT_TYPES if fmt in default]
