import logging
import os

from django.apps import apps
from django.core.management.base import CommandError
from django.http.response import mimetypes
from django.utils.module_loading import import_string
from tablib.core import UnsupportedFormat

from import_export.formats.base_formats import CSV, get_default_formats
from import_export.resources import modelresource_factory

logger = logging.getLogger(__name__)


def get_resource_class(model_or_resource_class):
    try:
        # First, try to load it as a resource class
        resource_class = import_string(model_or_resource_class)
        return resource_class
    except ImportError:
        pass

    try:
        if model_or_resource_class.count(".") == 1:
            app_label, model_name = model_or_resource_class.split(".")
            model = apps.get_model(app_label, model_name)
            if model:
                resource_class = modelresource_factory(model)
                return resource_class
    except LookupError:
        pass

    raise CommandError(
        f"Cannot import '{model_or_resource_class}' as a resource class or model."
    )


def get_mime_type_format_mapping():
    return {format.CONTENT_TYPE: format for format in get_default_formats()}


def get_extension_format_mapping():
    mapping = {}
    for format in get_default_formats():
        try:
            if not format.is_available():
                continue
            extensions = format().get_extensions()
        except (AttributeError, ImportError, TypeError, UnsupportedFormat):
            # A format whose dependency is missing, or which cannot report its
            # extensions, cannot import anything either, and must not break the
            # lookup for the formats which can. Debug level because this also
            # happens for valid configurations, such as an export-only format.
            logger.debug(
                "Skipping format %s for file extension detection",
                format,
                exc_info=True,
            )
            continue
        for extension in extensions:
            mapping[f".{extension.lower()}"] = format
    return mapping


def _get_format_class_for_extension(file_name):
    extension = os.path.splitext(file_name)[1].lower()
    if not extension:
        return None
    return get_extension_format_mapping().get(extension)


def get_format_class(format_name, file_name, encoding=None):
    if format_name:
        try:
            # Direct import attempt
            format_class = import_string(format_name)
        except ImportError:
            # Fallback to base_formats
            fallback_format_name = f"import_export.formats.base_formats.{format_name}"
            try:
                format_class = import_string(fallback_format_name)
            except ImportError:
                # fallback to uppercase format name
                try:
                    format_class = import_string(
                        f"import_export.formats.base_formats.{format_name.upper()}"
                    )
                except ImportError:
                    raise CommandError(
                        f"Cannot import '{format_name}' or '{fallback_format_name}'"
                        " format class."
                    )
        return format_class(encoding=encoding)

    else:
        # Determine MIME type from file name
        mimetype, file_encoding = mimetypes.guess_type(file_name)
        # The system can override the type of ".csv", for example Excel registers
        # it as "application/vnd.ms-excel" on Windows
        if os.path.splitext(file_name)[1].lower() == ".csv":
            mimetype = CSV.CONTENT_TYPE

        # mimetypes does not know every extension the formats support, for
        # example ".yaml" and ".yml", and a system can map an extension to a
        # type which is not in the format mapping, so fall back to the extension
        if not mimetype:
            format_class = _get_format_class_for_extension(file_name)
            if format_class is None:
                raise CommandError(
                    f"Cannot determine MIME type for '{file_name}'. "
                    " Please specify format with --format."
                )
            return format_class(encoding=encoding)

        try:
            format_class = get_mime_type_format_mapping()[mimetype]
            return format_class(encoding=encoding or file_encoding)
        except KeyError:
            format_class = _get_format_class_for_extension(file_name)
            if format_class is None:
                raise CommandError(
                    f"Cannot find format for MIME type '{mimetype}'."
                    " Please specify format with --format."
                )
            return format_class(encoding=encoding or file_encoding)


def get_default_format_names():
    return ", ".join([f.__name__ for f in get_default_formats()])
