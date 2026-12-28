import logging
import os
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth import get_permission_codename
from django.core import signing
from django.core.exceptions import (
    FieldError,
    ImproperlyConfigured,
    PermissionDenied,
)
from django.db import NotSupportedError
from django.db.models import Exists, OuterRef, QuerySet
from django.db.models.query import ModelIterable
from django.forms import MultipleHiddenInput
from django.http import HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import render
from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from .formats.base_formats import get_binary_formats
from .forms import (
    ConfirmImportForm,
    ExportItemsField,
    ImportForm,
    SelectableFieldsExportForm,
)
from .mixins import BaseExportMixin, BaseImportMixin
from .results import RowResult
from .signals import post_export, post_import
from .tmp_storages import TempFolderStorage

logger = logging.getLogger(__name__)
security_logger = logging.getLogger("django.security.import_export")

# Marker for "not configured on this ModelAdmin, use the setting", so that
# ``None`` can keep its documented meaning of "disable pagination".
UNSET = object()


class ImportExportMixinBase:
    def get_model_info(self):
        app_label = self.model._meta.app_label
        return (app_label, self.model._meta.model_name)

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        ie_template = getattr(self, "import_export_change_list_template", None)
        if ie_template is None or not self._is_changelist_response(response):
            return response
        # Render our own template, which extends whichever template Django
        # would otherwise have used (``change_list_template`` set by the user
        # or by another admin mixin, or Django's defaults).  This is resolved
        # per request rather than by assigning ``change_list_template`` at
        # init time, so it also works when a third party mixin declares
        # ``change_list_template`` as a read-only property (#2205).
        response.context_data["ie_base_change_list_template"] = (
            self._resolve_base_change_list_template(response.template_name)
        )
        response.template_name = ie_template
        return response

    @staticmethod
    def _is_changelist_response(response):
        # Only replace the response which renders the change list itself
        # (recognised by the ChangeList, ``cl``, in its context).  Actions may
        # return their own responses (e.g. a redirect, or the delete
        # confirmation page); these are left untouched.
        return (
            isinstance(response, TemplateResponse)
            and response.context_data is not None
            and "cl" in response.context_data
        )

    @staticmethod
    def _resolve_base_change_list_template(template_name):
        """
        Return the name of the template which the import / export change list
        template should ``{% extends %}``, from ``template_name`` (a single name
        or a list of candidate names, as accepted by ``TemplateResponse``).  A
        list is resolved to the first name which exists.
        """
        names = [template_name] if isinstance(template_name, str) else template_name
        chain = []
        for name in names:
            try:
                get_template(name)
            except TemplateDoesNotExist as e:
                chain.extend(e.chain)
                continue
            return name
        # ``chain`` keeps the loaders / paths tried, for Django's debug page
        raise TemplateDoesNotExist(", ".join(names), chain=chain)


class ImportMixin(BaseImportMixin, ImportExportMixinBase):
    """
    Import mixin.

    This is intended to be mixed with django.contrib.admin.ModelAdmin
    https://docs.djangoproject.com/en/dev/ref/contrib/admin/
    """

    #: template for change_list view
    import_export_change_list_template = "admin/import_export/change_list_import.html"
    #: template for import view
    import_template_name = "admin/import_export/import.html"
    #: form class to use for the initial import step
    import_form_class = ImportForm
    #: form class to use for the confirm import step
    confirm_form_class = ConfirmImportForm
    #: import data encoding
    from_encoding = "utf-8-sig"
    #: control which UI elements appear when import errors are displayed.
    #: Available options: 'message', 'row', 'traceback'
    import_error_display = ("message",)

    skip_admin_log = None
    # storage class for saving temporary files
    tmp_storage_class = None
    #: The number of seconds for which an uploaded import file can be confirmed.
    #: After this time the file has to be uploaded again.
    #: Set to ``None`` to disable the time limit.
    import_file_name_max_age = 86400
    #: number of rows rendered per page of the import preview.
    #: Defaults to ``IMPORT_EXPORT_PREVIEW_PAGE_SIZE``; ``None`` disables
    #: pagination for this ModelAdmin.
    import_preview_page_size = UNSET
    # session-key prefix for the GET-pagination metadata stash
    PAGINATION_SESSION_PREFIX = "django-import-export-preview-"

    def get_skip_admin_log(self):
        if self.skip_admin_log is None:
            return getattr(settings, "IMPORT_EXPORT_SKIP_ADMIN_LOG", False)
        else:
            return self.skip_admin_log

    def get_tmp_storage_class(self):
        if self.tmp_storage_class is None:
            tmp_storage_class = getattr(
                settings,
                "IMPORT_EXPORT_TMP_STORAGE_CLASS",
                TempFolderStorage,
            )
        else:
            tmp_storage_class = self.tmp_storage_class

        if isinstance(tmp_storage_class, str):
            tmp_storage_class = import_string(tmp_storage_class)
        return tmp_storage_class

    def get_tmp_storage_class_kwargs(self):
        """Override this method to provide additional kwargs to temp storage class."""
        return {}

    def has_import_permission(self, request):
        """
        Returns whether a request has import permission.
        """
        IMPORT_PERMISSION_CODE = getattr(
            settings, "IMPORT_EXPORT_IMPORT_PERMISSION_CODE", None
        )
        if IMPORT_PERMISSION_CODE is None:
            return True

        opts = self.opts
        codename = get_permission_codename(IMPORT_PERMISSION_CODE, opts)
        return request.user.has_perm(f"{opts.app_label}.{codename}")

    def get_urls(self):
        urls = super().get_urls()
        info = self.get_model_info()
        my_urls = [
            path(
                "process_import/",
                self.admin_site.admin_view(self.process_import),
                name="%s_%s_process_import" % info,
            ),
            path(
                "import/",
                self.admin_site.admin_view(self.import_action),
                name="%s_%s_import" % info,
            ),
        ]
        return my_urls + urls

    @method_decorator(require_POST)
    def process_import(self, request, **kwargs):
        """
        Perform the actual import action (after the user has confirmed the import)
        """
        if not self.has_import_permission(request):
            raise PermissionDenied

        confirm_form = self.create_confirm_form(request)
        if confirm_form.is_valid():
            # the file name must be the value which was issued to this user by
            # import_action(), otherwise any file in tmp storage could be read
            # and removed (GHSA-vf4g-4fvh-jffc)
            try:
                confirm_form.cleaned_data["import_file_name"] = (
                    self._unsign_import_file_name(
                        request, confirm_form.cleaned_data["import_file_name"]
                    )
                )
            except signing.BadSignature:
                return self._reject_import_file_name(request)

            import_formats = self.get_import_formats()
            input_format = import_formats[int(confirm_form.cleaned_data["format"])](
                encoding=self.from_encoding
            )
            tmp_storage_cls = self.get_tmp_storage_class()
            tmp_storage = tmp_storage_cls(
                name=confirm_form.cleaned_data["import_file_name"],
                **self.get_tmp_storage_class_kwargs(),
            )

            data = tmp_storage.read()
            dataset = input_format.create_dataset(data)
            result = self.process_dataset(dataset, confirm_form, request, **kwargs)

            tmp_storage.remove()
            self._drop_pagination_metadata(
                request, confirm_form.cleaned_data["import_file_name"]
            )

            return self.process_result(result, request)
        else:
            context = self.admin_site.each_context(request)
            context.update(
                {
                    "title": _("Import"),
                    "confirm_form": confirm_form,
                    "opts": self.model._meta,
                    "errors": confirm_form.errors,
                }
            )
            return TemplateResponse(request, [self.import_template_name], context)

    def process_dataset(
        self,
        dataset,
        form,
        request,
        **kwargs,
    ):
        # Get file_name from kwargs if provided, otherwise from form's cleaned_data
        # Must be extracted before passing kwargs to get_import_data_kwargs
        file_name = kwargs.pop("file_name", None)
        if file_name is None:
            file_name = form.cleaned_data.get("original_file_name")

        res_kwargs = self.get_import_resource_kwargs(request, form=form, **kwargs)
        resource = self.choose_import_resource_class(form, request)(**res_kwargs)
        imp_kwargs = self.get_import_data_kwargs(request=request, form=form, **kwargs)
        imp_kwargs["retain_instance_in_row_result"] = True

        return resource.import_data(
            dataset,
            dry_run=False,
            file_name=file_name,
            user=request.user,
            **imp_kwargs,
        )

    def process_result(self, result, request):
        self.generate_log_entries(result, request)
        self.add_success_message(result, request)
        post_import.send(sender=None, model=self.model)

        url = reverse(
            "admin:%s_%s_changelist" % self.get_model_info(),
            current_app=self.admin_site.name,
        )
        return HttpResponseRedirect(url)

    def generate_log_entries(self, result, request):
        if not self.get_skip_admin_log():
            self._log_actions(result, request)

    def add_success_message(self, result, request):
        opts = self.model._meta

        success_message = _(
            "Import finished: {} new, {} updated, {} deleted and {} skipped {}."
        ).format(
            result.totals[RowResult.IMPORT_TYPE_NEW],
            result.totals[RowResult.IMPORT_TYPE_UPDATE],
            result.totals[RowResult.IMPORT_TYPE_DELETE],
            result.totals[RowResult.IMPORT_TYPE_SKIP],
            opts.verbose_name_plural,
        )

        messages.success(request, success_message)

    def get_import_context_data(self, **kwargs):
        return self.get_context_data(**kwargs)

    def get_context_data(self, **kwargs):
        return {}

    def create_import_form(self, request):
        """
        .. versionadded:: 3.0

        Return a form instance to use for the 'initial' import step.
        This method can be extended to make dynamic form updates to the
        form after it has been instantiated.

        It is also called on preview page-navigation requests (see
        :ref:`pagination`). On those calls ``request.POST`` holds the values
        submitted on the original upload, but ``request.method`` is still
        ``"GET"`` and ``request.FILES`` is empty.

        You might also look to override the following:

        * :meth:`~import_export.admin.ImportMixin.get_import_form_class`
        * :meth:`~import_export.admin.ImportMixin.get_import_form_kwargs`
        * :meth:`~import_export.admin.ImportMixin.get_import_form_initial`
        * :meth:`~import_export.mixins.BaseImportMixin.get_import_resource_classes`
        """
        formats = self.get_import_formats()
        form_class = self.get_import_form_class(request)
        kwargs = self.get_import_form_kwargs(request)

        return form_class(formats, self.get_import_resource_classes(request), **kwargs)

    def get_import_form_class(self, request):
        """
        .. versionadded:: 3.0

        Return the form class to use for the 'import' step. If you only have
        a single custom form class, you can set the ``import_form_class``
        attribute to change this for your subclass.
        """
        return self.import_form_class

    def get_import_form_kwargs(self, request):
        """
        .. versionadded:: 3.0

        Return a dictionary of values with which to initialize the 'import'
        form (including the initial values returned by
        :meth:`~import_export.admin.ImportMixin.get_import_form_initial`).
        """
        return {
            "data": request.POST or None,
            "files": request.FILES or None,
            "initial": self.get_import_form_initial(request),
        }

    def get_import_form_initial(self, request):
        """
        .. versionadded:: 3.0

        Return a dictionary of initial field values to be provided to the
        'import' form.
        """
        return {}

    def create_confirm_form(self, request, import_form=None):
        """
        .. versionadded:: 3.0

        Return a form instance to use for the 'confirm' import step.
        This method can be extended to make dynamic form updates to the
        form after it has been instantiated. You might also look to
        override the following:

        * :meth:`~import_export.admin.ImportMixin.get_confirm_form_class`
        * :meth:`~import_export.admin.ImportMixin.get_confirm_form_kwargs`
        * :meth:`~import_export.admin.ImportMixin.get_confirm_form_initial`
        """
        form_class = self.get_confirm_form_class(request)
        kwargs = self.get_confirm_form_kwargs(request, import_form)
        return form_class(**kwargs)

    def get_confirm_form_class(self, request):
        """
        .. versionadded:: 3.0

        Return the form class to use for the 'confirm' import step. If you only
        have a single custom form class, you can set the ``confirm_form_class``
        attribute to change this for your subclass.
        """
        return self.confirm_form_class

    def get_confirm_form_kwargs(self, request, import_form=None):
        """
        .. versionadded:: 3.0

        Return a dictionary of values with which to initialize the 'confirm'
        form (including the initial values returned by
        :meth:`~import_export.admin.ImportMixin.get_confirm_form_initial`).
        """
        if import_form:
            # When initiated from `import_action()`, the 'posted' data
            # is for the 'import' form, not this one.
            data = None
            files = None
        else:
            data = request.POST or None
            files = request.FILES or None

        return {
            "data": data,
            "files": files,
            "initial": self.get_confirm_form_initial(request, import_form),
        }

    def get_confirm_form_initial(self, request, import_form):
        """
        .. versionadded:: 3.0

        Return a dictionary of initial field values to be provided to the
        'confirm' form.

        On the GET-side preview-pagination flow there is no uploaded file, so
        the storage-related values are read from the session entry written by
        the original POST. ``import_form`` is still a bound copy of the
        original upload form, so subclasses adding extra hidden fields to
        ``ConfirmImportForm`` can call ``super()`` and merge their own values
        from ``import_form.cleaned_data`` on both paths. The exception is a
        value which
        :meth:`~import_export.admin.ImportMixin.get_import_preview_form_data`
        leaves out of the session: it is not available on page navigation.

        Returns ``{}`` when ``import_form`` is ``None`` (e.g. the bound
        confirm form in ``process_import()``).
        """
        if self._is_preview_pagination_request(request):
            tmp_storage_name = os.path.basename(request.GET.get("import_file_name", ""))
            meta = self._get_pagination_metadata(request, tmp_storage_name)
            return {
                "import_file_name": meta.get("tmp_storage_name", tmp_storage_name),
                "original_file_name": meta.get("original_file_name", ""),
                "format": meta.get("format", ""),
                "resource": meta.get("resource", ""),
            }
        if import_form is None:
            return {}
        return {
            "import_file_name": import_form.cleaned_data[
                "import_file"
            ].tmp_storage_name,
            "original_file_name": import_form.cleaned_data["import_file"].name,
            "format": import_form.cleaned_data["format"],
            "resource": import_form.cleaned_data.get("resource", ""),
        }

    def get_import_data_kwargs(self, **kwargs):
        """
        Prepare kwargs for import_data.
        """
        form = kwargs.get("form")
        if form:
            kwargs.pop("form")
            return kwargs
        return kwargs

    def read_import_file(self, import_file):
        """
        Return the raw ``bytes`` of an uploaded file.
        """
        return b"".join(import_file.chunks())

    def write_to_tmp_storage(self, import_file):
        tmp_storage_cls = self.get_tmp_storage_class()
        tmp_storage = tmp_storage_cls(**self.get_tmp_storage_class_kwargs())
        tmp_storage.save(self.read_import_file(import_file))
        return tmp_storage

    def _get_import_file_name_salt(self, request):
        # the signature is only valid for the user who uploaded the file,
        # and for this model
        return "import_export.import_file_name:{}:{}".format(
            self.model._meta.label_lower,
            request.user.pk,
        )

    def _sign_import_file_name(self, request, name):
        """
        Return a signed value for the tmp storage name, which is passed to the
        browser in the 'confirm' form.  The base64 output contains no path
        separators.
        """
        # str(): a custom storage class can use a name which is not a string
        return signing.dumps(
            os.path.basename(str(name)),
            salt=self._get_import_file_name_salt(request),
        )

    def _unsign_import_file_name(self, request, value):
        """
        Return the tmp storage name from a value returned by
        :meth:`_sign_import_file_name`.

        :raises: ``django.core.signing.BadSignature`` if the value was not issued
          to this user for this model, or if it is older than
          :attr:`import_file_name_max_age`.
        """
        name = signing.loads(
            value,
            salt=self._get_import_file_name_salt(request),
            max_age=self.import_file_name_max_age,
        )
        if not isinstance(name, str):
            raise signing.BadSignature("Invalid import file name")
        return os.path.basename(name)

    def _create_signed_confirm_form(self, request, import_form, tmp_storage_name):
        confirm_form = self.create_confirm_form(request, import_form=import_form)
        # sign the name here (and not in get_confirm_form_initial()) so that
        # subclasses which override that method are also covered
        confirm_form.initial["import_file_name"] = self._sign_import_file_name(
            request, tmp_storage_name
        )
        return confirm_form

    def _reject_import_file_name(self, request):
        # The confirm form cannot be resubmitted successfully, so return the
        # user to the import form.
        security_logger.warning(
            "Import file name could not be verified: model=%s user=%s",
            self.model._meta.label_lower,
            request.user.pk,
        )
        messages.error(
            request,
            _(
                "The uploaded import file could not be verified, or the import "
                "has expired. Please upload the file again."
            ),
        )
        url = reverse(
            "admin:%s_%s_import" % self.get_model_info(),
            current_app=self.admin_site.name,
        )
        return HttpResponseRedirect(url)

    def add_data_read_fail_error_to_form(self, form, e):
        exc_name = repr(type(e).__name__)
        msg = _(
            "%(exc_name)s encountered while trying to read file. "
            "Ensure you have chosen the correct format for the file."
        ) % {"exc_name": exc_name}
        form.add_error("import_file", msg)

    def import_action(self, request, **kwargs):
        """
        Perform a dry_run of the import to make sure the import will not
        result in errors.  If there are no errors, save the user
        uploaded file to a local temp file that will be used by
        'process_import' for the actual import.
        """
        if not self.has_import_permission(request):
            raise PermissionDenied

        context = self.get_import_context_data()

        # Fail on a misconfigured page size before any tmp file or session
        # entry is written, rather than after the dry-run has run.
        self.get_import_preview_page_size()

        import_formats = self.get_import_formats()
        import_form = self.create_import_form(request)
        resources = None
        if request.POST:
            # A new upload supersedes the previous preview whether or not it
            # can be read: the upload form posts to action="", so a failed
            # re-upload from page N would otherwise leave the old preview
            # reachable (confirm button included) through the
            # import_file_name/page params still in the URL.
            self._evict_pagination_metadata(request)
        if request.POST and import_form.is_valid():
            input_format = import_formats[int(import_form.cleaned_data["format"])](
                encoding=self.from_encoding
            )
            import_file = import_form.cleaned_data["import_file"]

            if self.is_skip_import_confirm_enabled():
                # This setting means we are going to skip the import confirmation step.
                # Go ahead and process the file for import in a transaction
                # If there are any errors, we roll back the transaction.
                # rollback_on_validation_errors is set to True so that we rollback on
                # validation errors. If this is not done validation errors would be
                # silently skipped.
                data = self.read_import_file(import_file)
                try:
                    dataset = input_format.create_dataset(data)
                except Exception as e:
                    self.add_data_read_fail_error_to_form(import_form, e)
                else:
                    if not dataset:
                        import_form.add_error(
                            "import_file",
                            _(
                                "No valid data to import. Ensure your file "
                                "has the correct headers or data for import."
                            ),
                        )
                if not import_form.errors:
                    result = self.process_dataset(
                        dataset,
                        import_form,
                        request,
                        raise_errors=False,
                        rollback_on_validation_errors=True,
                        file_name=import_file.name,
                        **kwargs,
                    )
                    if not result.has_errors() and not result.has_validation_errors():
                        return self.process_result(result, request)
                    else:
                        context["result"] = result
            else:
                # first always write the uploaded file to disk as it may be a
                # memory file or else based on settings upload handlers
                tmp_storage = self.write_to_tmp_storage(import_file)
                # allows get_confirm_form_initial() to include both the
                # original and saved file names from form.cleaned_data
                import_file.tmp_storage_name = tmp_storage.name

                try:
                    # then read the raw bytes back; the format handles decoding
                    # warning, big files may exceed memory
                    data = tmp_storage.read()
                    dataset = input_format.create_dataset(data)
                except Exception as e:
                    self.add_data_read_fail_error_to_form(import_form, e)
                else:
                    if not dataset:
                        import_form.add_error(
                            "import_file",
                            _(
                                "No valid data to import. Ensure your file "
                                "has the correct headers or data for import."
                            ),
                        )

                if not import_form.errors:
                    # Stash original-upload metadata in the session so the GET
                    # pagination handler can re-derive the dry-run without
                    # round-tripping the original filename (PII) through the
                    # URL. Kept even if the dry-run reports errors, since the
                    # error rows are paginated too.
                    self._save_pagination_metadata(
                        request,
                        tmp_storage.name,
                        import_form=import_form,
                        original_file_name=import_file.name,
                        format_idx=import_form.cleaned_data["format"],
                        resource_idx=import_form.cleaned_data.get("resource", ""),
                    )

                    # prepare kwargs for import data, if needed
                    res_kwargs = self.get_import_resource_kwargs(
                        request, form=import_form, **kwargs
                    )
                    resource = self.choose_import_resource_class(import_form, request)(
                        **res_kwargs
                    )
                    resources = [resource]

                    # prepare additional kwargs for import_data, if needed
                    imp_kwargs = self.get_import_data_kwargs(
                        request=request, form=import_form, **kwargs
                    )
                    imp_kwargs.update(
                        tmp_storage_name=tmp_storage.name,
                        original_file_name=import_file.name,
                        user=request.user,
                    )
                    result = self.get_preview_result(resource, dataset, **imp_kwargs)
                    context["result"] = result
                    context["preview_query_base"] = urlencode(
                        {"import_file_name": os.path.basename(tmp_storage.name)}
                    )

                    if not result.has_errors() and not result.has_validation_errors():
                        context["confirm_form"] = self._create_signed_confirm_form(
                            request, import_form, tmp_storage.name
                        )
        elif self._is_preview_pagination_request(request):
            resources = self._handle_preview_pagination_get(
                request, context, import_formats, kwargs
            )

        if resources is None:
            res_kwargs = self.get_import_resource_kwargs(
                request=request, form=import_form, **kwargs
            )
            resource_classes = self.get_import_resource_classes(request)
            resources = [
                resource_class(**res_kwargs) for resource_class in resource_classes
            ]

        if "result" in context:
            self._add_preview_pagination_context(request, context)

        context.update(self.admin_site.each_context(request))

        context["title"] = _("Import")
        context["form"] = import_form
        context["opts"] = self.model._meta
        context["media"] = self.media + import_form.media
        context["fields_list"] = [
            (
                resource.get_display_name(),
                [f.column_name for f in resource.get_user_visible_import_fields()],
            )
            for resource in resources
        ]
        context["import_error_display"] = self.import_error_display

        request.current_app = self.admin_site.name
        return TemplateResponse(request, [self.import_template_name], context)

    def get_import_preview_page_size(self):
        """
        .. versionadded:: 5.0

        Return the number of rows rendered per page of the import preview.

        Defaults to the ``import_preview_page_size`` attribute, falling back
        to the ``IMPORT_EXPORT_PREVIEW_PAGE_SIZE`` setting (``100``). Return
        ``None`` to disable pagination and render every preview row on a
        single page.
        """
        page_size = self.import_preview_page_size
        source = f"{type(self).__name__}.import_preview_page_size"
        if page_size is UNSET:
            page_size = getattr(settings, "IMPORT_EXPORT_PREVIEW_PAGE_SIZE", 100)
            source = "IMPORT_EXPORT_PREVIEW_PAGE_SIZE"
        if page_size is None:
            return None
        # bool is an int subclass, so reject it explicitly.
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or page_size < 1
        ):
            raise ImproperlyConfigured(
                f"{source} must be a positive integer or None, got {page_size!r}."
            )
        return page_size

    @staticmethod
    def _parse_non_negative_int(value, default=0):
        try:
            result = int(value)
        except (TypeError, ValueError):
            return default
        return result if result >= 0 else default

    def _pagination_session_prefix(self):
        # Scoped per ModelAdmin so that uploads on different models' import
        # pages neither evict each other nor can be paged through each
        # other's import URL.
        # Dotted: app_label and model_name may both contain underscores.
        return "{}{}.{}-".format(self.PAGINATION_SESSION_PREFIX, *self.get_model_info())

    def _pagination_session_key(self, tmp_storage_name):
        return (
            f"{self._pagination_session_prefix()}"
            f"{os.path.basename(tmp_storage_name or '')}"
        )

    def get_import_preview_form_data(self, request, import_form):
        """
        .. versionadded:: 5.0

        Return the submitted import form values to hold in the session while
        the import preview is open, as a dict of ``{name: [values]}`` keyed by
        the HTML field name. Page navigation uses them to rebuild the import
        form (see :ref:`pagination`).

        The default returns the submitted value of every field declared on
        the import form. Override this to leave out a value which should not
        be stored in the session, for example because it is sensitive or
        large.

        On page navigation a field which is left out is cleaned as if it had
        not been submitted: a required field is absent from the form's
        ``cleaned_data``, and an optional field holds its empty value. Do not
        leave out a value which ``get_confirm_form_initial()`` copies to the
        confirm form, because it would be lost on every page after the first.

        The ``format`` and ``resource`` values are always stored, whatever
        this method returns.
        """
        return {
            name: request.POST.getlist(name)
            for name in (import_form.add_prefix(f) for f in import_form.fields)
            if name in request.POST
        }

    def _save_pagination_metadata(
        self,
        request,
        tmp_storage_name,
        *,
        import_form,
        original_file_name,
        format_idx,
        resource_idx,
    ):
        session = getattr(request, "session", None)
        if not tmp_storage_name or session is None:
            return
        self._evict_pagination_metadata(request)
        # QueryDict.setlist() would split a bare string into characters.
        form_data = {
            name: [values] if isinstance(values, str) else list(values)
            for name, values in self.get_import_preview_form_data(
                request, import_form
            ).items()
        }
        # Page navigation needs these two whatever the hook returned: without
        # them the rebuilt form is unbound, or selects the first resource.
        for field_name in ("format", "resource"):
            name = import_form.add_prefix(field_name)
            if name in request.POST:
                form_data[name] = request.POST.getlist(name)
        session[self._pagination_session_key(tmp_storage_name)] = {
            # TempFolderStorage names are absolute paths, so keep the full
            # name here: only the basename travels in the URL.
            "tmp_storage_name": tmp_storage_name,
            "original_file_name": original_file_name,
            "format": format_idx,
            "resource": resource_idx,
            # Only the ImportForm's own submitted values (no CSRF token, no
            # uploaded file), so that page navigation can rebuild a bound
            # ImportForm carrying any extra fields the subclass declared.
            "form_data": form_data,
        }

    def _evict_pagination_metadata(self, request):
        # Drop entries left by earlier uploads (abandoned previews, retries
        # after validation errors) so they cannot pile up in the session,
        # which matters for cookie-backed sessions.
        # Trade-off: one preview per ModelAdmin per session; an older tab's
        # page links then show the "expired" warning, though confirming from
        # it still works.
        session = getattr(request, "session", None)
        if session is None:
            return
        prefix = self._pagination_session_prefix()
        for key in list(session.keys()):
            if key.startswith(prefix):
                del session[key]

    def _get_pagination_metadata(self, request, tmp_storage_name):
        session = getattr(request, "session", None)
        if not tmp_storage_name or session is None:
            return {}
        return session.get(self._pagination_session_key(tmp_storage_name), {})

    def _drop_pagination_metadata(self, request, tmp_storage_name):
        session = getattr(request, "session", None)
        if not tmp_storage_name or session is None:
            return
        session.pop(self._pagination_session_key(tmp_storage_name), None)

    def get_preview_result(
        self,
        resource,
        dataset,
        *,
        tmp_storage_name="",
        original_file_name="",
        user=None,
        **imp_kwargs,
    ):
        """
        .. versionadded:: 5.0

        Produce the dry-run :class:`~import_export.results.Result` rendered
        on the import preview. Called once on the upload POST and again on
        every page-navigation GET.

        ``tmp_storage_name`` is the name of the temporary storage holding the
        uploaded file, the same on the upload and on every page navigation.
        See :ref:`pagination` for what the name contains and how to use it as
        a cache key. ``original_file_name`` is the name of the uploaded file,
        passed to ``import_data()`` as ``file_name``. ``user`` is the
        requesting user, passed to ``import_data()``. ``imp_kwargs`` is the
        dict returned by
        :meth:`~import_export.admin.ImportMixin.get_import_data_kwargs` for
        the request.

        Override this to cache the Result keyed by ``tmp_storage_name`` and
        avoid re-running the dry-run on every page click. On a
        page-navigation GET the temporary file has already been read and
        parsed before this method is called, so a cache skips the dry-run but
        not the parsing. The default implementation runs a full dry-run on
        each call.
        """
        return resource.import_data(
            dataset,
            dry_run=True,
            raise_errors=False,
            file_name=original_file_name,
            user=user,
            **imp_kwargs,
        )

    def _add_preview_pagination_context(self, request, context):
        # Paginate the dry-run preview so large imports do not render every
        # row at once, while still letting admins navigate every page. The
        # full Result is left untouched: confirm/process still imports every
        # row from the original tmp_storage file.
        page_size = self.get_import_preview_page_size()
        result = context["result"]
        # The errors / validation-errors / preview blocks in import.html are
        # mutually exclusive, so a single paginator over the active row set
        # is enough.
        if result.has_errors():
            rows = result.row_errors()
        elif result.has_validation_errors():
            rows = result.invalid_rows
        else:
            rows = result.valid_rows()
        if page_size is None or "preview_query_base" not in context:
            # Either pagination is switched off, or there is no tmp_storage
            # file to navigate back to (e.g. the skip-confirm flow rendering
            # errors) so there is nowhere for a "Next" link to point. Render
            # every row on a single page rather than hiding rows behind
            # unreachable navigation.
            page_size = max(len(rows), 1)
        paginator = self.get_paginator(request, rows, page_size)
        # Only honour ``page`` on page-navigation GETs: the upload form posts
        # to ``action=""``, so a re-upload from page N carries ``page=N`` in
        # the URL but must open the new preview on page 1.
        page_number = 1
        if self._is_preview_pagination_request(request):
            page_number = (
                self._parse_non_negative_int(request.GET.get("page"), default=1) or 1
            )
        context["preview_page"] = paginator.get_page(page_number)

    def _is_preview_pagination_request(self, request):
        if request.method != "GET":
            return False
        if "page" not in request.GET:
            return False
        return "import_file_name" in request.GET

    def _preview_unavailable(self, request, reason, exc_info=False):
        # The preview cannot be re-derived (expired session, missing or
        # unreadable temporary file, stale metadata). import_action falls
        # back to rendering the plain upload form (None = default resources),
        # so tell the user why, and drop the now-useless session entry.
        logger.debug(
            "import preview pagination unavailable: %s", reason, exc_info=exc_info
        )
        self._drop_pagination_metadata(
            request, os.path.basename(request.GET.get("import_file_name", ""))
        )
        messages.warning(
            request,
            _("The import preview has expired. Please upload the file again."),
        )
        return None

    def _handle_preview_pagination_get(self, request, context, import_formats, kwargs):
        # Re-derive the dry-run Result from the tmp_storage file written
        # during the original upload, so that GET-based page navigation
        # can render any preview page without re-uploading the file.
        tmp_storage_name = os.path.basename(request.GET.get("import_file_name", ""))
        if not tmp_storage_name:
            return self._preview_unavailable(request, "no import_file_name in query")

        metadata = self._get_pagination_metadata(request, tmp_storage_name)
        if not metadata:
            return self._preview_unavailable(request, "no session metadata")

        format_idx = self._parse_non_negative_int(metadata.get("format"), default=-1)
        if format_idx < 0 or format_idx >= len(import_formats):
            return self._preview_unavailable(request, "unknown import format")

        input_format = import_formats[format_idx](encoding=self.from_encoding)
        tmp_storage_cls = self.get_tmp_storage_class()
        tmp_storage = tmp_storage_cls(
            name=metadata.get("tmp_storage_name", tmp_storage_name),
            **self.get_tmp_storage_class_kwargs(),
        )
        try:
            data = tmp_storage.read()
            dataset = input_format.create_dataset(data)
        except Exception:
            return self._preview_unavailable(
                request, "temporary file could not be read", exc_info=True
            )
        if not dataset:
            # Truncated, swept or overwritten tmp file: never offer a confirm
            # button over an empty preview.
            return self._preview_unavailable(request, "temporary file is empty")

        # Rebuild an ImportForm bound to the same data the original upload
        # POSTed, so subclasses' extension hooks (choose_import_resource_class,
        # get_import_resource_kwargs, get_import_data_kwargs,
        # get_confirm_form_initial) see the same form they do on the POST
        # path, including any extra fields the subclass declared.
        form_data = QueryDict(mutable=True)
        for name, values in metadata.get("form_data", {}).items():
            form_data.setlist(name, values)
        form_data._mutable = False
        # Built through create_import_form() so a subclass adding fields
        # there sees the same form on page 2+ as on the upload POST. That
        # hook reads request.POST, so hand it the stored values for the
        # duration of the call; FILES is empty on a GET anyway. The method
        # stays "GET", which the create_import_form() docstring spells out.
        original_post = request.POST
        request.POST = form_data
        try:
            pagination_form = self.create_import_form(request)
        finally:
            request.POST = original_post
        # There is no uploaded file on a GET, so the form is never valid.
        # Clean it anyway: Django still populates cleaned_data for every
        # field which did validate, which is what the hooks above read. A
        # custom clean() indexing cleaned_data["import_file"] raises here
        # rather than adding an error. Carry on with the partial cleaned_data
        # rather than fail a page which rendered on upload, but log loudly
        # enough that an unrelated bug in the form's validation is not hidden.
        try:
            pagination_form.is_valid()
        except Exception:
            logger.warning(
                "import form validation raised on preview page navigation; "
                "there is no uploaded file on this request",
                exc_info=True,
            )

        res_kwargs = self.get_import_resource_kwargs(
            request, form=pagination_form, **kwargs
        )
        try:
            resource_class = self.choose_import_resource_class(pagination_form, request)
        except IndexError:
            return self._preview_unavailable(request, "unknown resource index")
        resource = resource_class(**res_kwargs)

        imp_kwargs = self.get_import_data_kwargs(
            request=request, form=pagination_form, **kwargs
        )
        imp_kwargs.update(
            tmp_storage_name=tmp_storage.name,
            original_file_name=metadata.get("original_file_name", ""),
            user=request.user,
        )
        result = self.get_preview_result(resource, dataset, **imp_kwargs)
        context["result"] = result
        context["preview_query_base"] = urlencode(
            {"import_file_name": os.path.basename(tmp_storage.name)}
        )

        if not result.has_errors() and not result.has_validation_errors():
            context["confirm_form"] = self._create_signed_confirm_form(
                request, pagination_form, tmp_storage.name
            )

        return [resource]

    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["has_import_permission"] = self.has_import_permission(request)
        return super().changelist_view(request, extra_context)

    def _log_actions(self, result, request):
        """
        Create appropriate LogEntry instances for the result.
        """
        rows = {}
        for row in result:
            rows.setdefault(row.import_type, [])
            rows[row.import_type].append(row.instance)

        self._create_log_entries(request.user.pk, rows)

    def _create_log_entries(self, user_pk, rows):
        logentry_map = {
            RowResult.IMPORT_TYPE_NEW: ADDITION,
            RowResult.IMPORT_TYPE_UPDATE: CHANGE,
            RowResult.IMPORT_TYPE_DELETE: DELETION,
        }
        missing = object()
        for import_type, instances in rows.items():
            action_flag = logentry_map.get(import_type, missing)
            if action_flag is not missing:
                self._create_log_entry(
                    user_pk, rows[import_type], import_type, action_flag
                )

    def _create_log_entry(self, user_pk, rows, import_type, action_flag):
        loggable = []
        for instance in rows:
            try:
                str(instance)
            except Exception:
                logger.warning(
                    "No log entry for %s pk=%s: str() failed",
                    instance._meta.label,
                    instance.pk,
                )
            else:
                loggable.append(instance)
        rows = loggable
        if len(rows) > 0:
            LogEntry.objects.log_actions(
                user_pk,
                rows,
                action_flag,
                change_message="%s through import_export" % import_type,
                single_object=len(rows) == 1,
            )


class ExportMixin(BaseExportMixin, ImportExportMixinBase):
    """
    Export mixin.

    This is intended to be mixed with
    `ModelAdmin <https://docs.djangoproject.com/en/stable/ref/contrib/admin/>`_.
    """

    #: template for change_list view
    import_export_change_list_template = "admin/import_export/change_list_export.html"
    #: template for export view
    export_template_name = "admin/import_export/export.html"
    #: export data encoding
    to_encoding = None
    #: Form class to use for the initial export step.
    #: Assign to :class:`~import_export.forms.ExportForm` if you would
    #: like to disable selectable fields feature.
    export_form_class = SelectableFieldsExportForm

    def get_urls(self):
        urls = super().get_urls()
        my_urls = [
            path(
                "export/",
                self.admin_site.admin_view(self.export_action),
                name="%s_%s_export" % self.get_model_info(),
            ),
        ]
        return my_urls + urls

    def has_export_permission(self, request):
        """
        Returns whether a request has export permission.
        """
        EXPORT_PERMISSION_CODE = getattr(
            settings, "IMPORT_EXPORT_EXPORT_PERMISSION_CODE", None
        )
        if EXPORT_PERMISSION_CODE is None:
            return True

        opts = self.opts
        codename = get_permission_codename(EXPORT_PERMISSION_CODE, opts)
        return request.user.has_perm(f"{opts.app_label}.{codename}")

    def get_export_queryset(self, request):
        """
        Returns export queryset. The queryset is obtained by calling
        ModelAdmin
        `get_queryset()
        <https://docs.djangoproject.com/en/dev/ref/contrib/admin/#django.contrib.admin.ModelAdmin.get_queryset>`_.

        Default implementation respects applied search and filters.
        """
        list_display = self.get_list_display(request)
        list_display_links = self.get_list_display_links(request, list_display)
        list_select_related = self.get_list_select_related(request)
        list_filter = self.get_list_filter(request)
        search_fields = self.get_search_fields(request)
        if self.get_actions(request):
            list_display = ["action_checkbox"] + list(list_display)

        ChangeList = self.get_changelist(request)
        changelist_kwargs = {
            "request": request,
            "model": self.model,
            "list_display": list_display,
            "list_display_links": list_display_links,
            "list_filter": list_filter,
            "date_hierarchy": self.date_hierarchy,
            "search_fields": search_fields,
            "list_select_related": list_select_related,
            "list_per_page": self.list_per_page,
            "list_max_show_all": self.list_max_show_all,
            "list_editable": self.list_editable,
            "model_admin": self,
            "sortable_by": self.sortable_by,
        }
        changelist_kwargs["search_help_text"] = self.search_help_text

        class ExportChangeList(ChangeList):
            def get_filters_params(self, params=None):
                """Strip params not intended as queryset filters.

                ``_changelist_filters`` is added by Django to change-view URLs
                when the user navigated there from a filtered changelist.  It is
                not a model field lookup and must be ignored, otherwise
                ``ChangeList`` raises ``IncorrectLookupParameters``.
                """
                result = super().get_filters_params(params)
                result.pop("_changelist_filters", None)
                return result

            def get_results(self, request):
                """
                Overrides ChangeList.get_results() to bypass default operations like
                pagination and result counting, which are not needed for export. This
                prevents executing unnecessary COUNT queries during ChangeList
                initialization.
                """
                pass

        cl = ExportChangeList(**changelist_kwargs)

        # get_queryset() is already called during initialization,
        # it is enough to get its results
        if hasattr(cl, "queryset"):
            return cl.queryset

        # Fallback in case the ChangeList doesn't have queryset attribute set
        return cl.get_queryset(request)

    def get_export_data(self, file_format, request, queryset, **kwargs):
        """
        Returns file_format representation for given queryset.
        """
        if not self.has_export_permission(request):
            raise PermissionDenied

        force_native_type = type(file_format) in get_binary_formats()
        data = self.get_data_for_export(
            request,
            queryset,
            force_native_type=force_native_type,
            **kwargs,
        )
        export_data = file_format.export_data(data)
        encoding = kwargs.get("encoding")
        if not file_format.is_binary() and encoding:
            export_data = export_data.encode(encoding)
        return export_data

    def get_export_context_data(self, **kwargs):
        return self.get_context_data(**kwargs)

    def get_context_data(self, **kwargs):
        return {}

    def get_export_form_class(self):
        """
        Get the form class used to read the export format.
        """
        return self.export_form_class

    def _bind_export_items_field(self, form, queryset, add=False):
        """
        Bind the form's ``export_items`` field to ``queryset``.

        With ``add``, a form without the field gets a hidden ``ExportItemsField``.
        A field of another type raises ``ImproperlyConfigured``.  Anything that is
        not a ``QuerySet``, such as a list from ``get_export_queryset()``, binds
        ``None``, so a selection fails closed rather than validate against a
        queryset declared on the field.

        A ``values()`` queryset is bound as a model queryset of the same rows.  One
        that cannot be filtered, such as a sliced or ``union()`` queryset, is bound
        as is, and a selection fails closed.
        """
        field = form.fields.get("export_items")
        if field is None:
            if not add:
                return
            field = form.fields["export_items"] = ExportItemsField(
                queryset=None, widget=MultipleHiddenInput, required=False
            )
        ExportItemsField.check_field(field)
        if not isinstance(queryset, QuerySet):
            queryset = None
        elif not issubclass(queryset._iterable_class, ModelIterable):
            try:
                rows = queryset.filter(pk=OuterRef("pk"))
            except (TypeError, NotSupportedError):
                pass
            else:
                queryset = queryset.model._base_manager.using(queryset.db).filter(
                    Exists(rows)
                )
        field.queryset = queryset

    def export_action(self, request):
        """
        Handles the default workflow for both the export form and the
        export of data to file.
        """
        if not self.has_export_permission(request):
            raise PermissionDenied

        form_type = self.get_export_form_class()
        formats = self.get_export_formats()
        queryset = self.get_export_queryset(request)
        # only skip the form for a direct export (e.g. the changelist 'Export'
        # button) - a POST carries data from the export form rendered by the
        # action flow, and must be processed as a form submission
        if self.is_skip_export_form_enabled() and not request.POST:
            response = self._do_file_export(formats[0](), request, queryset)
            if response is not None:
                return response
            # on export error, redirect back to the changelist with the
            # error message rather than rendering the skipped export form
            changelist_url = reverse(
                "%s:%s_%s_changelist"
                % (
                    self.admin_site.name,
                    self.model._meta.app_label,
                    self.model._meta.model_name,
                )
            )
            return HttpResponseRedirect(changelist_url)

        form = form_type(
            formats,
            self.get_export_resource_classes(request),
            data=request.POST or None,
        )
        # add the field if the action posts a selection the form lacks
        self._bind_export_items_field(
            form, queryset, add=form.add_prefix("export_items") in request.POST
        )
        if form.is_valid():
            file_format = formats[int(form.cleaned_data["format"])]()

            if "export_items" in form.changed_data:
                # this request has arisen from an Admin UI action: whatever
                # clean_export_items() returned, keep the export inside the
                # export queryset, as on v4
                field = form.fields["export_items"]
                key = field.to_field_name or "pk"
                selected = form.cleaned_data["export_items"]
                if isinstance(selected, QuerySet):
                    if field.to_field_name:
                        selected = selected.values_list(key, flat=True)
                else:
                    selected = field.prepare_value(selected)
                queryset = queryset.filter(**{f"{key}__in": selected})

            response = self._do_file_export(
                file_format, request, queryset, export_form=form
            )
            if response is not None:
                return response

        context = self.init_request_context_data(request, form)
        request.current_app = self.admin_site.name
        return TemplateResponse(request, [self.export_template_name], context=context)

    def changelist_view(self, request, extra_context=None):
        if extra_context is None:
            extra_context = {}
        extra_context["has_export_permission"] = self.has_export_permission(request)
        return super().changelist_view(request, extra_context)

    def get_export_filename(self, request, queryset, file_format):
        return super().get_export_filename(file_format)

    def init_request_context_data(self, request, form):
        context = self.get_export_context_data()
        context.update(self.admin_site.each_context(request))
        context["title"] = _("Export")
        context["form"] = form
        context["opts"] = self.model._meta
        context["fields_list"] = [
            (
                res.get_display_name(),
                [
                    field.column_name
                    for field in res(
                        **self.get_export_resource_kwargs(request)
                    ).get_user_visible_export_fields()
                ],
            )
            for res in self.get_export_resource_classes(request)
        ]
        return context

    def _do_file_export(self, file_format, request, queryset, export_form=None):
        """
        Export the queryset to file and return the file response.
        Returns ``None`` if the export failed with a ``ValueError`` or
        ``FieldError`` (issue #1723) - the error is added to ``messages``
        and the caller decides which page to render.
        """
        try:
            export_data = self.get_export_data(
                file_format,
                request,
                queryset,
                encoding=self.to_encoding,
                export_form=export_form,
            )
        except (ValueError, FieldError) as e:
            messages.error(request, str(e))
            return None
        content_type = file_format.get_content_type()
        response = HttpResponse(export_data, content_type=content_type)
        response["Content-Disposition"] = 'attachment; filename="{}"'.format(
            self.get_export_filename(request, queryset, file_format),
        )
        post_export.send(sender=None, model=self.model)
        return response


class ImportExportMixin(ImportMixin, ExportMixin):
    """
    Import and export mixin.
    """

    #: template for change_list view
    import_export_change_list_template = (
        "admin/import_export/change_list_import_export.html"
    )


class ImportExportModelAdmin(ImportExportMixin, admin.ModelAdmin):
    """
    Subclass of ModelAdmin with import/export functionality.
    """


class ExportActionMixin(ExportMixin):
    """
    Mixin with export functionality implemented as an admin action.
    """

    #: template for change form
    change_form_template = "admin/import_export/change_form.html"

    #: Flag to indicate whether to show 'export' button on change form
    show_change_form_export = True

    # This action will receive a selection of items as a queryset,
    # store them in the context, and then render the 'export' admin form page,
    # so that users can select file format and resource

    def change_view(self, request, object_id, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context["show_change_form_export"] = (
            self.show_change_form_export and self.has_export_permission(request)
        )
        return super().change_view(
            request,
            object_id,
            form_url,
            extra_context=extra_context,
        )

    def response_change(self, request, obj):
        # called if the export is triggered from the instance detail page.
        if "_export-item" in request.POST:
            return self.export_admin_action(
                request, self.model.objects.filter(pk=obj.pk)
            )
        return super().response_change(request, obj)

    @admin.action(description=_("Export selected %(verbose_name_plural)s"))
    def export_admin_action(self, request, queryset):
        """
        Action runs on POST from instance action menu (if enabled).
        """
        formats = self.get_export_formats()
        # Honor both skip flags so IMPORT_EXPORT_SKIP_ADMIN_EXPORT_UI /
        # skip_export_form also skip the action and change-form confirm UI,
        # matching the documented behaviour.
        if (
            self.is_skip_export_form_from_action_enabled()
            or self.is_skip_export_form_enabled()
        ):
            file_format = formats[0]()
            response = self._do_file_export(file_format, request, queryset)
            if response is not None:
                return response
            # on export error, redirect back to the originating page
            # (changelist or change form)
            return HttpResponseRedirect(request.get_full_path())

        form_type = self.get_export_form_class()
        formats = self.get_export_formats()
        form = form_type(
            formats=formats,
            resources=self.get_export_resource_classes(request),
            initial={"export_items": list(queryset.values_list("pk", flat=True))},
        )
        self._bind_export_items_field(form, queryset, add=True)
        key = form.fields["export_items"].to_field_name
        if key:
            form.initial["export_items"] = list(queryset.values_list(key, flat=True))
        context = self.init_request_context_data(request, form)

        # this is necessary to render the FORM action correctly
        # i.e. so the POST goes to the correct URL
        export_url = reverse(
            "%s:%s_%s_export"
            % (
                self.admin_site.name,
                self.model._meta.app_label,
                self.model._meta.model_name,
            )
        )

        # Preserve admin changelist filters by including request GET parameters
        # This fixes issue #2097 where applied filters are lost during export
        if request.GET:
            export_url += "?" + urlencode(request.GET)

        context["export_url"] = export_url

        return render(request, "admin/import_export/export.html", context=context)

    def get_actions(self, request, action_location=None):
        """
        Adds the export action to the list of available actions.

        ``action_location`` was added in Django 6.1 (``ActionLocation.CHANGE_LIST``
        or ``ActionLocation.CHANGE_FORM``).  ``None`` means the change list, which
        is also what Django itself defaults to.  The export action is only offered
        on the change list.
        """
        # only forward the parameter when given, so that Django < 6.1 (which
        # does not accept it) keeps working unchanged
        kwargs = {} if action_location is None else {"action_location": action_location}
        actions = super().get_actions(request, **kwargs)
        export_action = self.get_action("export_admin_action", **kwargs)
        if export_action is not None and self.has_export_permission(request):
            actions["export_admin_action"] = export_action
        return actions


class ExportActionModelAdmin(ExportActionMixin, admin.ModelAdmin):
    """
    Subclass of ModelAdmin with export functionality implemented as an
    admin action.
    """


class ImportExportActionModelAdmin(ImportMixin, ExportActionModelAdmin):
    """
    Subclass of ExportActionModelAdmin with import/export functionality.
    Export functionality is implemented as an admin action.
    """
