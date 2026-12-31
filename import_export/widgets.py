import json
import logging
import numbers
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import django
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import F
from django.utils import timezone
from django.utils.dateparse import parse_duration
from django.utils.encoding import force_str, smart_str
from django.utils.formats import number_format, sanitize_separators
from django.utils.translation import gettext_lazy as _

from import_export.exceptions import WidgetError
from import_export.utils import resolve_model

logger = logging.getLogger(__name__)

# The default value of ``sys.get_int_max_str_digits()``.
DEFAULT_INT_MAX_STR_DIGITS = 4300


def get_int_max_str_digits():
    """
    Returns the maximum number of digits allowed for integer conversion.

    This is the value of ``sys.get_int_max_str_digits()``, unless the limit has
    been disabled with ``sys.set_int_max_str_digits(0)``.  In that case the
    Python default (4300) is returned, because the conversion would otherwise be
    unprotected.
    """
    return sys.get_int_max_str_digits() or DEFAULT_INT_MAX_STR_DIGITS


def format_datetime(value, datetime_format):
    # handle correct formatting of dates
    # see https://code.djangoproject.com/ticket/32738
    format_ = django.utils.formats.sanitize_strftime_format(datetime_format)
    return value.strftime(format_)


def _is_blank(value):
    """
    Returns ``True`` if an imported value for a related model lookup is empty.

    A numeric ``0`` (including ``Decimal``, ``Fraction``, and NumPy integers) is a
    valid identifier, so it is not blank.  ``False`` is blank.
    """
    if isinstance(value, numbers.Number):
        return isinstance(value, bool) and not value
    return not value


def _to_integral_int(value):
    """
    Returns ``int(value)`` if ``value`` is a finite non-boolean, non-int number
    equal to an integer (e.g. ``1.0``, ``Decimal("0.0")``, ``Fraction(0)``),
    or ``None`` otherwise.
    """
    if isinstance(value, (bool, int)) or not isinstance(value, numbers.Number):
        return None
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, Decimal):
        if value.is_finite() and value == value.to_integral_value():
            return int(value)
        return None
    try:
        int_value = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int_value if value == int_value else None


def _cache_key_part(value):
    """
    Returns the string used in a ``CachedForeignKeyWidget`` cache key.

    A numeric value with no fractional part (such as ``1.0`` or ``Decimal("0.0")``)
    is converted to an integer first, because ``ForeignKeyWidget.clean()`` looks
    up integral numbers as ``int`` first.
    """
    int_value = _to_integral_int(value)
    if int_value is not None:
        value = int_value
    return str(value)


class _ParseDateTimeMixin:
    """Internal Mixin for shared logic with date and datetime conversions."""

    def __init__(
        self,
        format=None,
        input_formats=None,
        default_format="%Y-%m-%d",
        coerce_to_string=True,
    ):
        super().__init__(coerce_to_string=coerce_to_string)
        self.formats = (format,) if format else (input_formats or (default_format,))

    def _parse_value(self, value, value_type):
        """Attempt to parse the value using the provided formats.
        Raise ValueError if parsing fails."""
        if not value:
            return None
        if value_type is date:
            if isinstance(value, datetime):
                if settings.USE_TZ and timezone.is_aware(value):
                    value = timezone.make_naive(value, timezone.get_default_timezone())
                return value.date()
            if isinstance(value, date):
                return value
        elif value_type is datetime:
            if isinstance(value, datetime):
                return value
            if isinstance(value, date):
                return datetime(value.year, value.month, value.day)
        elif value_type is time:
            if isinstance(value, time):
                return value
            if isinstance(value, datetime):
                return value.time()

        for format_ in self.formats:
            try:
                parsed_date = datetime.strptime(value, format_)
                if value_type is date:
                    return parsed_date.date()
                if value_type is time:
                    return parsed_date.time()
                return parsed_date
            except (ValueError, TypeError) as e:
                logger.debug(str(e))
        raise ValueError("Value could not be parsed using defined formats.")

    #: The largest difference absorbed when a numeric (e.g. xlsx) round-trip
    #: rounds a value.  Spreadsheet storage is accurate to well under a
    #: millisecond, so any larger difference is a genuine change.  Set to
    #: ``timedelta(0)`` to require an exact match.
    rounding_tolerance = timedelta(milliseconds=1)

    def is_equal(self, instance_value, original_value, **kwargs):
        """
        Compare two ``datetime`` or ``time`` values, treating the imported
        value as unchanged if it could be an unmodified export of the
        persisted value.

        The imported value is considered unchanged if it is within
        :attr:`rounding_tolerance` of either:

        1. the persisted value itself.  This is what a native (xlsx) export
           produces, allowing for the spreadsheet's own numeric rounding,
           which can carry a value across a second boundary (for example
           ``12:54:31.999900`` becoming ``12:54:32.000000``).
        2. the persisted value after a round-trip through this widget's
           :meth:`render` and :meth:`clean`.  This is what a text export
           produces, at whatever precision the widget's format preserves.
           The default formats (``"%Y-%m-%d %H:%M:%S"`` and ``"%H:%M:%S"``)
           drop sub-second precision, so re-importing unmodified,
           previously-exported data yields a value which differs from the
           persisted one only by its microseconds.  See #2018.

        A genuine edit satisfies neither, so for example ``12:54:31.500000``
        persisted and ``12:54:32`` imported is correctly detected as a change,
        as is a sub-second edit when the format or export preserves
        microseconds.  The one ambiguity is a value within
        :attr:`rounding_tolerance` below a second boundary which is edited to
        that boundary: it is indistinguishable from spreadsheet rounding and
        is treated as unchanged.

        Values are compared as instants, so timezone-aware values in different
        zones compare correctly, including during a daylight-saving fold.  A
        timezone-aware value is never equal to a naive one.  Values which are
        not both ``datetime`` or both ``time`` instances (for example ``None``
        or ``date`` values) are compared with plain equality.

        :param instance_value: The value on the instance after the row has
            been applied.
        :param original_value: The value from the previously persisted
            instance.
        :returns: ``True`` if the values are equal under the rules above.
        """
        for value_type in (datetime, time):
            if isinstance(instance_value, value_type) and isinstance(
                original_value, value_type
            ):
                break
        else:
            return instance_value == original_value

        if (instance_value.utcoffset() is None) != (original_value.utcoffset() is None):
            # a timezone-aware value is never equal to a naive one
            return False
        if self._within_tolerance(instance_value, original_value):
            return True
        try:
            round_tripped = self.clean(self.render(original_value))
        except ValueError:
            # the persisted value cannot be rendered or re-parsed with this
            # widget's configuration, so no text round-trip can match it
            return False
        return isinstance(round_tripped, value_type) and self._within_tolerance(
            instance_value, round_tripped
        )

    def _within_tolerance(self, value, other):
        delta = abs(self._as_datetime(value) - self._as_datetime(other))
        return delta <= self.rounding_tolerance

    @staticmethod
    def _as_datetime(value):
        """
        Convert a ``time`` to a ``datetime`` on an arbitrary fixed date so that
        two values can be subtracted. Other values are returned unchanged.
        """
        if isinstance(value, time):
            return datetime.combine(date(2000, 1, 1), value)
        return value


class Widget:
    """
    A Widget handles converting between import and export representations.
    """

    def __init__(self, coerce_to_string=True):
        """
        :param coerce_to_string: If True, :meth:`~import_export.widgets.Widget.render`
          will return a string representation of the value, otherwise the value is
          returned.
        """
        self.coerce_to_string = coerce_to_string

    def clean(self, value, row=None, **kwargs):
        """
        Returns an appropriate python object for an imported value.
        For example, a date string will be converted to a python datetime instance.

        :param value: The value to be converted to a native type.
        :param row: A dict containing row key/value pairs.
        :param **kwargs: Optional kwargs.
        """
        return value

    def render(self, value, **kwargs):
        """
        Returns an export representation of a python value.

        :param value: The python value to be rendered.

        :return: By default, this value will be a string, with ``None`` values returned
          as empty strings.
        """
        return force_str(value) if value is not None else ""

    def is_equal(self, instance_value, original_value, **kwargs):
        r"""
        Compare the value on an instance being imported against the previously
        persisted value.  This is used by
        :meth:`~import_export.resources.Resource.skip_row` and by the import
        preview diff, which does not show a change for values that are equal
        but render differently (for example ``Decimal("1.60")`` and
        ``Decimal("1.6")``).

        By default this is a plain equality check. Widgets whose
        :meth:`render` loses precision on round-trip (for example,
        ``DateTimeWidget``'s default text format has no sub-second
        precision) should override this to compare values at the
        same precision that would actually survive an export, so
        that re-importing unmodified, previously-exported data is
        correctly detected as unchanged.

        :param instance_value: The value on the instance after the row has
            been applied.  For most fields this is the cleaned value from the
            import row, but for a readonly field, a column absent from the
            import file, or an empty cell where ``saves_null_values`` is
            ``False``, it is the persisted value itself.
        :param original_value: The value from the previously persisted
            instance.
        :param \**kwargs: Optional keyword arguments.  ``row`` is the import
            row as a ``dict``.
        """
        return instance_value == original_value


class NumberWidget(Widget):
    """
    Widget for converting numeric fields.
    """

    def is_empty(self, value):
        if isinstance(value, str):
            value = value.strip()
        # 0 is not empty
        return value is None or value == ""

    def render(self, value, **kwargs):
        if self.coerce_to_string and not kwargs.get("force_native_type"):
            return (
                ""
                if value is None or not isinstance(value, numbers.Number)
                else "" + number_format(value)
            )
        return value


class FloatWidget(NumberWidget):
    """
    Widget for converting float fields.
    """

    def clean(self, value, row=None, **kwargs):
        """
        Converts the input value to a Python float.

        :param value: The value to be converted to float. Can be a string or numeric
            type.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A Python float instance, or None if value is empty.
        :raises ValueError: If the value cannot be converted to float.
        """
        if self.is_empty(value):
            return None
        return float(sanitize_separators(value))


class IntegerWidget(NumberWidget):
    """
    Widget for converting integer fields.
    """

    def clean(self, value, row=None, **kwargs):
        """
        Converts the input value to a Python integer.

        Uses Decimal for precise conversion to handle locale-specific number formatting.

        :param value: The value to be converted to integer. Can be a string or
            numeric type.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A Python int instance, or None if value is empty.
        :raises ValueError: If the value cannot be converted to integer, or if
            its magnitude exceeds ``sys.get_int_max_str_digits()`` digits.
        :raises InvalidOperation: If Decimal conversion fails.
        """
        if self.is_empty(value):
            return None
        d = Decimal(sanitize_separators(value))
        # Reject values whose magnitude would make the Decimal-to-int conversion
        # disproportionately expensive. ``sys.set_int_max_str_digits`` does not
        # guard ``Decimal.__int__``, so the same limit is applied explicitly.
        # See GHSA-fcgw-hjjv-4rh6.
        max_digits = get_int_max_str_digits()
        if d.is_finite() and d.adjusted() >= max_digits:
            raise ValueError(
                f"the value's magnitude exceeds the maximum of {max_digits} "
                "digits allowed for integer conversion"
            )
        return int(d)


class DecimalWidget(NumberWidget):
    """
    Widget for converting decimal fields.
    """

    def clean(self, value, row=None, **kwargs):
        """
        Converts the input value to a Python Decimal for precise numeric operations.

        :param value: The value to be converted to Decimal. Can be a string or
            numeric type.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A Python Decimal instance, or None if value is empty.
        :raises InvalidOperation: If the value cannot be converted to Decimal.
        """
        if self.is_empty(value):
            return None
        return Decimal(force_str(sanitize_separators(value)))


class CharWidget(Widget):
    """
    Widget for converting text fields.

    :param allow_blank:  If True, then :meth:`~import_export.widgets.Widget.clean`
      will return null values as empty strings, otherwise as ``None``.
    """

    def __init__(self, coerce_to_string=True, allow_blank=True):
        """ """
        self.allow_blank = allow_blank
        super().__init__(coerce_to_string)

    def clean(self, value, row=None, **kwargs):
        """
        Converts the input value to a string, handling None values based on
        allow_blank setting.

        :param value: The value to be converted to string.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A string representation of the value. Returns empty string if
            value is None
            and ``allow_blank`` is True, otherwise returns None.
        """
        val = super().clean(value, row, **kwargs)
        if val is None:
            return "" if self.allow_blank is True else None
        return force_str(val)

    def render(self, value, **kwargs):
        if self.coerce_to_string:
            return "" if value is None else force_str(value)
        return value


class BooleanWidget(Widget):
    """
    Widget for converting boolean fields.

    The widget assumes that ``True``, ``False``, and ``None`` are all valid
    values, as to match Django's `BooleanField
    <https://docs.djangoproject.com/en/dev/ref/models/fields/#booleanfield>`_.
    That said, whether the database/Django will actually accept NULL values
    will depend on if you have set ``null=True`` on that Django field.

    Recognizes standard boolean representations. For custom boolean values,
    see :ref:`custom_boolean_handling` in the advanced usage documentation.
    """

    TRUE_VALUES = ["1", 1, True, "true", "TRUE", "True"]
    FALSE_VALUES = ["0", 0, False, "false", "FALSE", "False"]
    NULL_VALUES = ["", None, "null", "NULL", "none", "NONE", "None"]

    def __init__(self, coerce_to_string=True):
        """ """
        super().__init__(coerce_to_string)

    def clean(self, value, row=None, **kwargs):
        """
        Converts the input value to a Python boolean or None.

        Recognizes common string representations of boolean values:
        - True values: '1', 1, True, 'true', 'TRUE', 'True'
        - False values: '0', 0, False, 'false', 'FALSE', 'False'
        - Null values: '', None, 'null', 'NULL', 'none', 'NONE', 'None'

        :param value: The value to be converted to boolean.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: True, False, or None depending on the input value.
        """
        if isinstance(value, str):
            # Cells from CSV/spreadsheet imports often carry padding
            # (e.g. " true" after a comma); without stripping, a padded
            # true/null value would silently import as False.
            # Whitespace-only values keep their previous meaning
            # (False) instead of becoming "" in NULL_VALUES.
            stripped = value.strip()
            if stripped:
                value = stripped
        if value in self.NULL_VALUES:
            return None
        return True if value in self.TRUE_VALUES else False

    def render(self, value, **kwargs):
        """
        :return: ``True`` is represented as ``1``, ``False`` as ``0``, and
          ``None``/NULL as an empty string.

          If ``coerce_to_string`` is ``False``, the python Boolean type is
          returned (may be ``None``).
        """
        if self.coerce_to_string and not kwargs.get("force_native_type"):
            if value in self.NULL_VALUES or not type(value) is bool:
                return ""
            return self.TRUE_VALUES[0] if value else self.FALSE_VALUES[0]
        return value


class DateWidget(_ParseDateTimeMixin, Widget):
    """
    Widget for converting date fields to Python date instances.

    Takes optional ``format`` parameter. If none is set, either
    ``settings.DATE_INPUT_FORMATS`` or ``"%Y-%m-%d"`` is used.
    """

    def __init__(self, format=None, coerce_to_string=True):
        super().__init__(
            format, settings.DATE_INPUT_FORMATS, "%Y-%m-%d", coerce_to_string
        )

    def clean(self, value, row=None, **kwargs):
        """
        Converts a date string to a Python date instance using configured formats.

        Attempts to parse the value using formats specified during widget
        initialization.
        If no format was provided, uses ``settings.DATE_INPUT_FORMATS`` or "%Y-%m-%d".

        :param value: A date string to be parsed, or an existing date or datetime
            instance (datetimes are converted to dates).
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A Python date instance, or None if value is empty.
        :raises ValueError: If the value cannot be parsed using any of the
            defined formats.
        """
        return self._parse_value(value, date)

    def render(self, value, **kwargs):
        if self.coerce_to_string is False or kwargs.get("force_native_type"):
            return value
        if not value or not isinstance(value, date):
            return ""
        return format_datetime(value, self.formats[0])


class DateTimeWidget(_ParseDateTimeMixin, Widget):
    """
    Widget for converting datetime fields to Python datetime instances.

    Takes optional ``format`` parameter. If none is set, either
    ``settings.DATETIME_INPUT_FORMATS`` or ``"%Y-%m-%d %H:%M:%S"`` is used.
    """

    def __init__(self, format=None, coerce_to_string=True):
        super().__init__(
            format,
            settings.DATETIME_INPUT_FORMATS,
            "%Y-%m-%d %H:%M:%S",
            coerce_to_string,
        )

    def clean(self, value, row=None, **kwargs):
        """
        :param value: A datetime string to be parsed, or an existing datetime or
            date instance (dates are converted to midnight datetimes).
        :returns: A python datetime instance.
        :raises: ValueError if the value cannot be parsed using defined formats.
        """
        dt = self._parse_value(value, datetime)
        if dt is None:
            return None
        if settings.USE_TZ and timezone.is_naive(dt):
            return timezone.make_aware(dt)
        return dt

    def render(self, value, **kwargs):
        if not value or not isinstance(value, datetime):
            return ""
        if settings.USE_TZ:
            value = timezone.localtime(value)

        force_native_type = kwargs.get("force_native_type")
        if self.coerce_to_string is False or force_native_type:
            # binary formats such as xlsx must not have tz set
            return value.replace(tzinfo=None) if force_native_type else value

        return format_datetime(value, self.formats[0])


class TimeWidget(_ParseDateTimeMixin, Widget):
    """
    Widget for converting time fields.

    Takes optional ``format`` parameter. If none is set, either
    ``settings.DATETIME_INPUT_FORMATS`` or ``"%H:%M:%S"`` is used.
    """

    def __init__(self, format=None, coerce_to_string=True):
        super().__init__(
            format, settings.TIME_INPUT_FORMATS, "%H:%M:%S", coerce_to_string
        )

    def clean(self, value, row=None, **kwargs):
        """
        :param value: A time string to be parsed, or an existing time or datetime
            instance (datetimes are converted to times).
        :returns: A python time instance.
        :raises: ValueError if the value cannot be parsed using defined formats.
        """
        return self._parse_value(value, time)

    def render(self, value, **kwargs):
        if self.coerce_to_string is False or kwargs.get("force_native_type"):
            return value
        if not value or not isinstance(value, time):
            return ""
        return value.strftime(self.formats[0])


class DurationWidget(Widget):
    """
    Widget for converting time duration fields.
    """

    def clean(self, value, row=None, **kwargs):
        """
        :returns: A python duration instance.
        :raises: ValueError if the value cannot be parsed.
        """
        if isinstance(value, timedelta):
            return value

        # Only ``None`` and empty (or whitespace-only) strings mean "no
        # value". Everything else must parse to a duration.
        if value is None or (isinstance(value, str) and not value.strip()):
            return None

        try:
            if isinstance(value, numbers.Number):
                # Numbers are interpreted as seconds, mirroring how a
                # numeric string (e.g. ``"3600"``) parses.
                duration = timedelta(seconds=value)
            else:
                duration = parse_duration(
                    value.strip() if isinstance(value, str) else value
                )
        except (ValueError, TypeError, OverflowError) as e:
            logger.debug(str(e))
            raise ValueError(_("Value could not be parsed."))

        # ``parse_duration()`` returns ``None`` when no pattern matches
        # rather than raising.
        if duration is None:
            raise ValueError(_("Value could not be parsed."))
        return duration

    def render(self, value, **kwargs):
        if self.coerce_to_string is False or kwargs.get("force_native_type"):
            return value
        if value is None or not type(value) is timedelta:
            return ""
        return str(value)


class SimpleArrayWidget(Widget):
    """
    Widget for an Array field. Can be used for Postgres' Array field.

    :param separator: Defaults to ``','``
    """

    def __init__(self, separator=None, coerce_to_string=True):
        if separator is None:
            separator = ","
        self.separator = separator
        super().__init__(coerce_to_string=coerce_to_string)

    def clean(self, value, row=None, **kwargs):
        """
        Converts a separated string into a Python array.

        Splits the input string by the configured separator. Empty strings result
        in empty arrays rather than arrays containing empty strings.

        :param value: A string containing values separated by the configured separator,
            or a list or tuple of values, as produced by JSON and YAML imports.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A Python list derived from splitting the value by separator.
            Returns an empty list if value is None or empty.
        """
        if isinstance(value, (list, tuple)):
            return list(value)
        if value is None:
            return []
        if not isinstance(value, str):
            raise ValueError(
                f"Value must be a string, list or tuple, not "
                f"{type(value).__name__}: {value!r}"
            )
        return value.split(self.separator) if value else []

    def render(self, value, **kwargs):
        """
        :return: A string with values separated by ``separator``.
          If ``coerce_to_string`` is ``False``, the native array will be returned.
          If ``value`` is None, None will be returned if ``coerce_to_string``
            is ``False``, otherwise an empty string will be returned.
        """
        if value is None:
            return "" if self.coerce_to_string is True else None
        if not self.coerce_to_string:
            return value
        return self.separator.join(str(v) for v in value)


class JSONWidget(Widget):
    """
    Widget for a JSON object
    (especially required for jsonb fields in PostgreSQL database.)

    :param value: Defaults to JSON format.
    The widget covers two cases: Proper JSON string with double quotes, else it
    tries to use single quotes and then convert it to proper JSON.
    """

    def clean(self, value, row=None, **kwargs):
        """
        Parses the input value as JSON and returns the corresponding Python object.

        Attempts to parse as valid JSON first, then falls back to single-quote format
        by converting single quotes to double quotes before parsing.

        :param value: A JSON string to be parsed, or an already-parsed value,
            as produced by JSON and YAML imports.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: The parsed Python object (dict, list, etc.) or None if value is empty.
        :raises JSONDecodeError: If the value cannot be parsed as JSON.
        :raises ValueError: If an already-parsed value is not JSON serialisable.
        """
        val = super().clean(value)
        if val is None or val == "":
            return None
        if not isinstance(val, (str, bytes, bytearray)):
            try:
                # allow_nan=False rejects NaN/Infinity, which are not
                # valid JSON. Return the round-tripped value so the
                # cleaned value matches what is stored (e.g. non-string
                # dict keys become strings, tuples become lists).
                return json.loads(json.dumps(val, allow_nan=False))
            except (TypeError, ValueError) as e:
                raise ValueError(f"Value is not JSON serialisable: {val!r}") from e
        try:
            return json.loads(val)
        except json.decoder.JSONDecodeError:
            if isinstance(val, str):
                return json.loads(val.replace("'", '"'))
            raise

    def render(self, value, **kwargs):
        """
        Set the ``sort_json_keys`` keyword argument to ``True`` to sort the
        keys in JSON objects.

        :return: A JSON formatted string derived from ``value``.
          ``coerce_to_string`` has no effect on the return value.
        """
        if value is None:
            return None
        return json.dumps(value, sort_keys=kwargs.get("sort_json_keys", False))


class RelatedModelWidgetMixin:
    """
    Mixin for widgets which reference a related model.

    The ``model`` attribute may be set either to a model class or to an
    ``"app_label.ModelName"`` string, so that a resource does not need to
    import models from other apps directly.  A string is resolved to the model
    class via the app registry immediately if the registry is ready, so that a
    misspelled name fails at startup.  If the registry is not yet ready, the
    string is resolved the first time ``model`` is accessed.
    """

    @property
    def model(self):
        if isinstance(self._model, str):
            self._model = resolve_model(self._model)
        return self._model

    @model.setter
    def model(self, value):
        if isinstance(value, str) and apps.models_ready:
            value = resolve_model(value)
        self._model = value


class ForeignKeyWidget(RelatedModelWidgetMixin, Widget):
    """
    Widget for a ``ForeignKey`` field which looks up a related model using
    either the PK or a user specified field that uniquely identifies the
    instance in both export and import.

    The lookup field defaults to using the primary key (``pk``) as lookup
    criterion but can be customized to use any field on the related model.

    Unlike specifying a related field in your resource like so…

    ::

        class Meta:
            fields = ('author__name',)

    …using a :class:`~import_export.widgets.ForeignKeyWidget` has the
    advantage that it can not only be used for exporting, but also importing
    data with foreign key relationships.

    Here's an example on how to use
    :class:`~import_export.widgets.ForeignKeyWidget` to lookup related objects
    using ``Author.name`` instead of ``Author.pk``::

        from import_export import fields, resources
        from import_export.widgets import ForeignKeyWidget

        class BookResource(resources.ModelResource):
            author = fields.Field(
                column_name='author',
                attribute='author',
                widget=ForeignKeyWidget(Author, 'name'))

            class Meta:
                fields = ('author',)

    :param model: The Model the ForeignKey refers to (required).  Either a
        model class or an ``"app_label.ModelName"`` string.  See
        :class:`~import_export.widgets.RelatedModelWidgetMixin`.
    :param field: A field on the related model used for looking up a particular
        object.
    :param use_natural_foreign_keys: Use natural key functions to identify
        related object, default to False
    """

    def __init__(
        self,
        model,
        field="pk",
        use_natural_foreign_keys=False,
        key_is_id=False,
        **kwargs,
    ):
        self.model = model
        self.field = field
        self.key_is_id = key_is_id
        self.use_natural_foreign_keys = use_natural_foreign_keys
        if use_natural_foreign_keys is True and key_is_id is True:
            raise WidgetError(
                _("use_natural_foreign_keys and key_is_id cannot both be True")
            )
        super().__init__(**kwargs)

    def get_queryset(self, value, row, *args, **kwargs):
        """
        Returns a queryset of all objects for this Model.

        Overwrite this method if you want to limit the pool of objects from
        which the related object is retrieved.

        :param value: The field's value in the dataset.
        :param row: The dataset's current row.
        :param \\*args:
            Optional args.
        :param \\**kwargs:
            Optional kwargs.

        As an example; if you'd like to have ForeignKeyWidget look up a Person
        by their pre- **and** lastname column, you could subclass the widget
        like so::

            class FullNameForeignKeyWidget(ForeignKeyWidget):
                def get_queryset(self, value, row, *args, **kwargs):
                    return self.model.objects.filter(
                        first_name__iexact=row["first_name"],
                        last_name__iexact=row["last_name"]
                    )
        """
        return self.model.objects.all()

    def clean(self, value, row=None, **kwargs):
        """
        :return: a single Foreign Key instance derived from the args.
          ``None`` can be returned if the value passed is a null value.

        :param value: The field's value in the dataset.
        :param row: The dataset's current row.
        :param \\**kwargs:
            Optional kwargs.
        :raises: ``ObjectDoesNotExist`` if no valid instance can be found.
        """
        val = super().clean(value)
        if self.use_natural_foreign_keys:
            # a number is never a valid natural key, so 0 is treated as empty here
            return self.get_instance_by_natural_key(value) if val else None
        if _is_blank(val):
            return None
        int_value = _to_integral_int(value)
        if int_value is not None:
            # xlrd reads every numeric cell as a float, and Decimal/Fraction
            # values such as Decimal("0.0") may also be integral, so look up
            # the integer form first, then fall back to the original value for
            # a text field which holds "1.0"
            try:
                obj = self.get_instance_by_lookup_fields(int_value, row, **kwargs)
            except ObjectDoesNotExist:
                obj = self.get_instance_by_lookup_fields(value, row, **kwargs)
        else:
            obj = self.get_instance_by_lookup_fields(value, row, **kwargs)
        if self.key_is_id:
            return obj.pk
        return obj

    def get_instance_by_natural_key(self, value):
        # natural keys will always be a tuple, which ends up as a json list.
        value = json.loads(value)
        return self.model.objects.get_by_natural_key(*value)

    def get_instance_by_lookup_fields(self, value, row, **kwargs):
        lookup_kwargs = self.get_lookup_kwargs(value, row, **kwargs)
        return self.get_queryset(value, row, **kwargs).get(**lookup_kwargs)

    def get_lookup_kwargs(self, value, row, **kwargs):
        """
        :return: the key value pairs used to identify a model instance.
          Override this to customize instance lookup.

        :param value: The field's value in the dataset.
        :param row: The dataset's current row.
        :param \\**kwargs:
            Optional kwargs.
        """
        return {self.field: value}

    def render(self, value, **kwargs):
        """
        :return: A string representation of the related value.
          If ``use_natural_foreign_keys``, the value's natural key is returned.
          ``coerce_to_string`` has no effect on the return value.
        """

        if self.key_is_id:
            # 0 is a valid key, so only None renders empty
            return "" if value is None else value

        if value is None:
            return ""

        attrs = self.field.split("__")
        for attr in attrs:
            try:
                if self.use_natural_foreign_keys:
                    # inbound natural keys must be a json list.
                    return json.dumps(value.natural_key())
                else:
                    value = getattr(value, attr, None)
            except (ValueError, ObjectDoesNotExist):
                # needs to have a primary key value before a many-to-many
                # relationship can be used.
                return None
            if value is None:
                return None

        return value


class _CachedQuerySetWrapper:
    """
    A wrapper around a Django QuerySet that caches its results in a dictionary
    for quick lookups.

    This class has the same 'get()' method signature as a QuerySet
    because it is intended to be used as a drop-in replacement for QuerySet
    in case of ForeignKeyWidget that calls 'get()' method for every row
    in the import dataset.
    """

    def __init__(self, queryset):
        self.queryset = queryset
        self.model = queryset.model

    def _get_instances(self, queryset, fields):
        """
        Converts a queryset into a dictionary mapping lookup fields values
        to lists of instances. The values of the returned dict are lists
        to handle potential multiple instances with the same lookup fields values.
        """
        if hasattr(self, "_instances"):
            return self._instances

        self._instances = defaultdict(list)
        for instance in queryset:
            values = [getattr(instance, field) for field in fields]
            key = tuple(_cache_key_part(v) for v in values)
            self._instances[key].append(instance)
            # also index the plain str() form, so that a string such as "1.00"
            # still matches a stored Decimal("1.00")
            str_key = tuple(str(v) for v in values)
            if str_key != key:
                self._instances[str_key].append(instance)

        return self._instances

    def get(self, **lookup_fields):
        # Plain tuples, so no namedtuple class is created on every call.
        instances = self._get_instances(self.queryset, lookup_fields)
        values = lookup_fields.values()
        key = tuple(_cache_key_part(v) for v in values)
        result = instances.get(key) or instances.get(tuple(str(v) for v in values), [])

        if len(result) == 1:
            return result[0]

        if len(result) == 0:
            raise self.model.DoesNotExist(
                "%s matching query does not exist." % self.model._meta.object_name
            )
        raise self.model.MultipleObjectsReturned(
            "get() returned more than one %s -- it returned %s!"
            % (self.model._meta.object_name, len(result))
        )


class CachedForeignKeyWidget(ForeignKeyWidget):
    """
    A :class:`~import_export.widgets.ForeignKeyWidget` subclass that caches
    the queryset results to minimize database hits during import. The default
    :class:`~import_export.widgets.ForeignKeyWidget` makes query for each row,
    which can be inefficient for large imports. This widget fetches all related
    instances once and caches them in memory for subsequent lookups.

    Using this class has some limitations:

    - It does not support caching when ``use_natural_foreign_keys=True`` is set.

    - It calls :meth:`~import_export.widgets.ForeignKeyWidget.get_queryset` only once,
      so if the queryset depends on the row data, this widget may not work as expected.
      You must be sure that the queryset is static for all rows.
      Avoid using :class:`~import_export.widgets.CachedForeignKeyWidget`
      in the following way::

            class FullNameForeignKeyWidget(CachedForeignKeyWidget):
                def get_queryset(self, value, row, *args, **kwargs):
                    return self.model.objects.filter(
                        first_name__iexact=row["first_name"],
                        last_name__iexact=row["last_name"]
                    )

      It makes more sense to filter by static values::

            class ActiveForeignKeyWidget(CachedForeignKeyWidget):
                def get_queryset(self, value, row, *args, **kwargs):
                    return self.model.objects.filter(active=True)

    - It stores data in a hash table where the key is a tuple of the fields that
      returned by :meth:`~import_export.widgets.ForeignKeyWidget.get_lookup_kwargs`.
      You must be sure that the lookup fields are the same for all rows.
      If the lookup fields differ between rows, this widget may not work as expected.
      The following example is incorrect usage::

            class MultiColumnForeignKeyWidget(CachedForeignKeyWidget):
                def get_lookup_kwargs(self, value, row, **kwargs):
                    if row['active'] == 'yes':
                        return {self.field: value, 'active': True}
                    else:
                        return {self.field: value, 'inactive': True}

    - It does not support complex lookups like ``__gt`` or ``__lt`` in the
    ``get_lookup_kwargs()``.
      For example, the following code won't work::

            class BookForeignKeyWidget(CachedForeignKeyWidget):
                def get_lookup_kwargs(self, value, row, **kwargs):
                    return {f'{self.field}__gt': value}

    :param model: The Model the ForeignKey refers to (required).  Either a
        model class or an ``"app_label.ModelName"`` string.  See
        :class:`~import_export.widgets.RelatedModelWidgetMixin`.
    :param field: A field on the related model used for looking up a particular
        object.
    :param use_natural_foreign_keys: Use natural key functions to identify
        related object, default to False
    """

    def _contains_relations(self):
        return "__" in self.field

    def get_queryset(self, value, row, *args, **kwargs):
        queryset = super().get_queryset(value, row, *args, **kwargs)
        if self._contains_relations():
            queryset = queryset.annotate(
                django_import_export_cached_lookup=F(self.field)
            )
        return queryset

    def get_lookup_kwargs(self, value, row, **kwargs):
        if self._contains_relations():
            return {"django_import_export_cached_lookup": value}
        return super().get_lookup_kwargs(value, row, **kwargs)

    def get_instance_by_lookup_fields(self, value, row, **kwargs):
        if not hasattr(self, "_cached_qs"):
            queryset = self.get_queryset(value, row, **kwargs)
            self._cached_qs = _CachedQuerySetWrapper(queryset)

        lookup_kwargs = self.get_lookup_kwargs(value, row, **kwargs)
        return self._cached_qs.get(**lookup_kwargs)


class ManyToManyWidget(RelatedModelWidgetMixin, Widget):
    """
    Widget that converts between representations of a ManyToMany relationships
    as a list and an actual ManyToMany field.

    :param model: The model the ManyToMany field refers to (required).  Either
        a model class or an ``"app_label.ModelName"`` string.  See
        :class:`~import_export.widgets.RelatedModelWidgetMixin`.
    :param separator: Defaults to ``','``.
    :param field: A field on the related model. Default is ``pk``.
    """

    def __init__(self, model, separator=None, field=None, **kwargs):
        if separator is None:
            separator = ","
        if field is None:
            field = "pk"
        self.model = model
        self.separator = separator
        self.field = field
        super().__init__(**kwargs)

    def get_queryset(self, value, row, *args, **kwargs):
        """
        Returns a queryset of all objects for this Model.

        Override this method to limit the pool of objects from which related
        objects are retrieved.

        :param value: The field's value in the dataset.
        :param row: The dataset's current row.
        :param \\*args: Optional args.
        :param \\**kwargs: Optional kwargs.
        :return: A QuerySet containing all objects for this model.
        """
        return self.model.objects.all()

    def clean(self, value, row=None, **kwargs):
        """
        Converts a separated string of values into a QuerySet for ManyToMany
        relationships.

        Splits the input by the configured separator and looks up model instances
        using the specified field. Filters out empty values after splitting.
        Already-parsed sequences of values, such as the list produced by a
        JSON or YAML import, are accepted as they are.

        :param value: String of separated values, a single numeric value, or
            a list or tuple of values.
        :param row: The current row being processed.
        :param **kwargs: Optional keyword arguments.
        :returns: A QuerySet containing the related model instances, or an empty
            QuerySet
            if no value provided.
        """
        if _is_blank(value):
            return self.model.objects.none()
        queryset = self.get_queryset(value, row, **kwargs)
        if isinstance(value, numbers.Number):
            int_value = int(value)
            if value != int_value:
                raise ValueError(
                    _("Value '%(value)s' is not an integer.") % {"value": value}
                )
            ids = [int_value]
        elif isinstance(value, (list, tuple)):
            ids = [item.strip() if isinstance(item, str) else item for item in value]
            # Filter out empty values, but keep a numeric zero, which is a
            # valid lookup value.
            ids = [item for item in ids if item not in (None, "")]
        else:
            ids = value.split(self.separator)
            ids = filter(None, [i.strip() for i in ids])
        return queryset.filter(**{"%s__in" % self.field: ids})

    def render(self, value, **kwargs):
        """
        :return: A string with values separated by ``separator``.
          ``None`` values are returned as empty strings.
          ``coerce_to_string`` has no effect on the return value.
        """
        if value is not None:
            ids = [smart_str(getattr(obj, self.field)) for obj in value.all()]
            return self.separator.join(ids)
        return ""

    def is_equal(self, instance_value, original_value, **kwargs):
        r"""
        Compare two collections of related objects, ignoring order.

        :param instance_value: An iterable of related model instances parsed
            from the imported row (see :meth:`clean`).
        :param original_value: An iterable of the related model instances
            currently persisted for the original instance.
        :param \**kwargs: Optional keyword arguments.  ``row`` is the import
            row as a ``dict``.
        :returns: ``True`` if both collections contain the same objects, as
            determined by primary key.
        """
        return sorted(v.pk for v in instance_value) == sorted(
            v.pk for v in original_value
        )
