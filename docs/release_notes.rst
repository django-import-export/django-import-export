=============
Release Notes
=============

v4.4.7
------

.. _release_notes_signed_import_file_name:

* This release patches a security issue in the Admin import confirmation step.

  When import confirmation is enabled (the default), the uploaded file is written to temporary storage and its name
  is passed to the browser in a hidden ``import_file_name`` field of the confirmation form.  Previously, the name
  submitted with the confirmation was used without checking that it had been issued to the user.  A staff user with
  import permission could submit a different name, causing a file which they did not upload to be read, imported
  (if it could be parsed in the selected format) and then removed.

  The impact depends on the temporary storage class:

  * :class:`~import_export.tmp_storages.TempFolderStorage` (the default): any file in the system temporary
    directory which the web process can access, if its name is known.
  * :class:`~import_export.tmp_storages.CacheStorage`: only another pending import, if its randomly generated name
    is known.
  * :class:`~import_export.tmp_storages.MediaStorage`: any file directly inside the storage's ``MEDIA_FOLDER``, if
    its name is known.  With the default folder (``django-import-export``) this is only another pending import.
    If you have changed ``MEDIA_FOLDER``, other files in that folder were exposed (with ``MEDIA_FOLDER=None``, the
    files at the root of the storage).

  The fix is as follows:

  * The ``import_file_name`` value in the confirmation form is now signed using Django's
    `cryptographic signing <https://docs.djangoproject.com/en/stable/topics/signing/>`_, and is only accepted by
    :meth:`~import_export.admin.ImportMixin.process_import` for the user who uploaded the file and the model it was
    uploaded for, and for one day after the upload.  Any other value is rejected: no file is read or removed, the user is returned to the import
    form with an error message, and a warning is logged to the ``django.security.import_export`` logger.
  * :class:`~import_export.tmp_storages.TempFolderStorage` now creates files with a ``django-import-export-``
    prefix, always resolves names inside the temporary directory, and raises ``SuspiciousFileOperation`` for a name
    which does not have the prefix.

  All users are advised to upgrade.  Things to be aware of when upgrading:

  * An import which was uploaded before the upgrade and has not yet been confirmed cannot be confirmed afterwards.
    The file has to be uploaded again.  During a rolling deployment, a confirmation which is handled by a server
    running the previous version will fail, and the file has to be uploaded again.
  * An import now has to be confirmed within one day of the file being uploaded, otherwise the file has to be
    uploaded again.  The time limit can be changed, or disabled with ``None``, using the
    :attr:`~import_export.admin.ImportMixin.import_file_name_max_age` attribute of your admin class (a number of
    seconds).  Note that :class:`~import_export.tmp_storages.CacheStorage` already removes files after one day.
  * Code or tests which POST to ``process_import()`` with a hand-built ``import_file_name`` no longer work.  Use
    the value from the confirmation form returned by ``import_action()`` instead.
  * The submitted ``import_file_name`` is now an opaque signed value.  Code which reads it from ``request.POST``,
    or in the ``clean_import_file_name()`` or ``clean()`` method of a custom confirmation form, no longer receives
    the name of the temporary file.  The name is available from ``cleaned_data`` of the confirmation form once the
    base ``process_import()`` has verified it, for example in ``process_dataset()``.
  * If you have overridden ``process_import()`` without calling the base implementation, your override does not
    get this fix and will receive the signed value.  Review it against the new implementation.
  * If you have overridden ``import_action()`` without calling the base implementation, the confirmation form which
    it creates will be rejected, because the name it contains is not signed.  Review it against the new
    implementation.
  * If you call ``TempFolderStorage`` directly with your own file names, or have a subclass which creates its own
    files but does not override ``get_full_path()``, those names now need the ``django-import-export-`` prefix
    (see ``TempFolderStorage.FILE_PREFIX``).

v4.4.6
------

.. _release_notes_pk_unchanged_on_update:

* This release patches a potential data corruption issue that can occur in certain configurations.  It is related
  to the issue :ref:`fixed in v4.4.2 <release_notes_force_insert_on_create>`, which did not cover rows classified
  as updates.

  Installations are potentially affected if all of the following are true:

  1. ``import_id_fields`` identifies rows by a field other than the primary key.
  2. The primary key is a writable field on the resource (this is the default for a ``ModelResource`` unless it
     is removed using :attr:`~import_export.options.ResourceOptions.fields` or
     :attr:`~import_export.options.ResourceOptions.exclude`, or declared ``readonly``).
  3. The import file supplies a primary key column.

  Previously, if a row matched an existing instance using ``import_id_fields`` but supplied a different primary key,
  the primary key of the loaded instance was replaced with the value from the file before the instance was saved.
  Django then updated the row which had that primary key, rather than the row which was loaded.  The values of the
  loaded instance, including fields omitted from the import, were written over the other row, the loaded row was
  left unchanged, and the import reported a successful update.  If no row had the supplied primary key, a copy of the
  loaded instance was inserted instead.

  This is a security issue where :meth:`~import_export.resources.Resource.get_queryset` is overridden to restrict
  the rows a user may update (for example per-tenant or per-user filtering), or where the model's default manager
  filters rows.  A user with import permission could overwrite a record outside their scope by supplying the
  identifier of a record they can access, together with the primary key of a record they cannot.

  The fix is that the primary key of an existing instance can no longer be changed by an import.  Such rows are now
  reported as errors and are not saved.  Rows where the supplied primary key matches the loaded instance, and
  rows which do not supply a primary key, are unaffected.  All users are advised to upgrade.

  A primary key column which is present but empty is treated as not having been supplied, so the loaded instance is
  updated.  Previously such a row was inserted as a copy of the loaded instance.

  The imported primary key is compared with the existing value in Python, after both have been converted by the
  model field.  If your database treats two different values as equal (for example a text primary key with a
  case-insensitive collation), a row which supplies the primary key in a different form is rejected.

  Imports using :attr:`~import_export.options.ResourceOptions.use_bulk` did not overwrite the other row, because
  Django rejected the batch, but these rows are now reported with the same error.

  This release also extends both this fix and the :ref:`v4.4.2 fix <release_notes_force_insert_on_create>` to models
  which use multi-table inheritance, where the primary key of each parent model is a separate attribute of the
  instance:

  - The primary key of a parent model can no longer be changed when an existing instance is updated.
  - An instance classified as new can no longer update an existing row of a parent model.  Previously, if the import
    supplied the primary key of a parent row which had no corresponding child row, the parent row was overwritten and
    the import reported the row as new.  The insert is now forced for each parent model, so these rows are reported as
    errors (``IntegrityError``).  This means that an import can no longer be used to create a child row for a parent
    row which already exists.

    With Django 5.0 and later, ``force_insert`` is passed to ``save()`` as a tuple of model classes for these models.
    With earlier versions of Django, the existence of each parent row is checked with an additional query before the
    instance is saved.

  If you cannot upgrade, stop the primary key being written from the import file.  Either omit it from the resource
  using the :attr:`~import_export.options.ResourceOptions.fields` or
  :attr:`~import_export.options.ResourceOptions.exclude` options, or declare it as ``readonly``::

    class BookResource(resources.ModelResource):
        id = fields.Field(attribute="id", column_name="id", readonly=True)

        class Meta:
            model = Book
            import_id_fields = ("name",)

v4.4.4
------

.. _release_notes_export_admin_action:

* The label of the "export selected" admin action is now read from
  :meth:`~import_export.admin.ExportActionMixin.export_admin_action` itself, via Django's ``admin.action``
  decorator, instead of being set in :meth:`~import_export.admin.ExportActionMixin.get_actions`.  This was
  required to support Django 6.1, which deprecates overriding ``get_actions()`` without the new
  ``action_location`` parameter and, with the old signature, disables all change form actions on the admin.

  If you override ``export_admin_action()`` in your ``ModelAdmin``, the override must now carry its own
  description, otherwise the action appears in the admin as "Export admin action" instead of
  "Export selected <objects>".  Decorate the override::

    from django.contrib import admin
    from django.utils.translation import gettext_lazy as _

    class BookAdmin(ExportActionModelAdmin):
        @admin.action(description=_("Export selected %(verbose_name_plural)s"))
        def export_admin_action(self, request, queryset):
            ...

  A custom description set this way is now honoured, whereas previously it was ignored.

  Overriding ``get_actions()`` is unaffected.  An override which declares the Django 6.1 ``action_location``
  parameter can now pass it through to ``super()``.

v4.4.3
------

.. _release_notes_integer_widget_dos:

* This release patches a denial-of-service vulnerability in :class:`~import_export.widgets.IntegerWidget`.

  ``IntegerWidget.clean()`` converted imported values using ``int(Decimal(value))`` with no bound on the
  value's magnitude.  A value written in exponent notation, such as ``1e1000000``, is cheap to parse as a
  ``Decimal`` but forces Python to expand every digit when converted to ``int``, a cost that grows
  superlinearly with the digit count.  A single such value could stall the importing process for several
  seconds while pinning a CPU core, and a file containing many such rows multiplied the cost.

  ``IntegerWidget`` is the default widget for all integer model fields, including the ``id`` column used by
  every resource that does not override ``import_id_fields``, so almost every import was affected.  The stall
  occurred during the initial dry run, before the confirmation step.  Python's
  ``sys.set_int_max_str_digits()`` limit did not protect this path, as it only guards conversions between
  ``int`` and ``str``, not ``Decimal.__int__``.

  This was an availability issue only.  The resulting integers exceed the range of any standard database
  integer column, so no data could be written or corrupted through this path.

  The fix rejects values whose magnitude exceeds ``sys.get_int_max_str_digits()`` digits (4300 by default)
  before the conversion is attempted.  Such values are now reported as row errors.  Values within the limit,
  including those in exponent notation such as ``1e5``, are unaffected, and no value a standard integer column
  could store is rejected.  All users are advised to upgrade.

  If you import integers larger than the default limit into a field that can store them, raise the limit with
  ``sys.set_int_max_str_digits()``; the widget honours the configured value.

  From v4.4.6, if the limit has been disabled with ``sys.set_int_max_str_digits(0)``, the widget applies the default
  limit of 4300 digits.  In earlier releases every integer value was rejected in this case.
  If you disabled the limit in order to import integers of more than 4300 digits, set an explicit limit which is
  large enough for your data instead, for example ``sys.set_int_max_str_digits(10000)``.

  If you subclass :class:`~import_export.widgets.IntegerWidget` and override ``clean()``, you receive this fix
  automatically only if your override delegates to ``super().clean()``.  An override that reimplements the
  ``int(Decimal(...))`` conversion itself is not protected, and should apply the same magnitude check before
  converting.

  If you cannot upgrade, either of the following prevents the stall:

  - Set :ref:`IMPORT_EXPORT_IMPORT_PERMISSION_CODE` to restrict import access to trusted users.
  - Subclass :class:`~import_export.widgets.IntegerWidget`, override ``clean()`` to reject values whose
    magnitude exceeds a sensible bound before calling ``super().clean()``, and assign the subclass to the
    integer fields on your resources.  This suits deployments where all staff legitimately need import
    permission.

v4.4.2
------

.. _release_notes_force_insert_on_create:

* This release patches a potential data corruption issue that can occur in certain configurations.

  Installations are potentially affected if the following are true:

  1. The instance loader does not find the existing row, either because the queryset has been filtered or because
     ``import_id_fields`` identifies rows by a field other than the primary key.
  2. The import file supplies the primary key of an existing row.

  The fix is that instances classified as new during import are now saved with ``force_insert=True``.

  Previously,  if an import file supplied a primary key which already existed in the database but which was not found
  by the instance loader, the new instance was saved with that primary key and Django updated the existing row.
  Fields omitted from the import were reset to their defaults, the preview reported the row as new, and the admin log
  recorded an addition, so the overwrite left no visible trace.  This occurred when:

  - :meth:`~import_export.resources.Resource.get_queryset` was overridden to restrict the rows a user may update (for
    example per-tenant or per-user filtering).  A user with import permission could overwrite records outside their
    scope by supplying the record's primary key.
  - the model's default manager filters rows (for example a soft-delete manager), since the default
    ``get_queryset()`` returns ``model.objects.all()``.  Importing the primary key of a soft-deleted record overwrote
    it and reset the deleted flag.
  - ``import_id_fields`` identified rows by a field other than the primary key, but the file also contained the
    primary key column.  A row whose identifier matched no existing instance was classified as new, and if its primary
    key value belonged to an existing row, that row was overwritten.

  Such rows are now reported as errors (``IntegrityError``) and the existing row is left unchanged.  All users are
  advised to upgrade.

  If you relied on this behaviour to update rows by primary key, include the primary key in ``import_id_fields`` so
  that the existing instance is loaded and updated explicitly.

  If you have overridden :meth:`~import_export.resources.Resource.do_instance_save`, review it to ensure that
  ``is_create`` is honoured.

  If any of your models override ``save()``, the override must accept ``*args`` and ``**kwargs`` and pass them to
  ``super().save()``, as required by Django.  An override declared as ``def save(self)`` will now fail with a
  ``TypeError`` when a new instance is imported, because ``force_insert`` is passed as a keyword argument.

  If you have understood the implications and need to restore the previous behaviour, override
  :meth:`~import_export.resources.Resource.do_instance_save` to call ``instance.save()`` without ``force_insert``.
  Note that this reinstates the overwrite described above for your resource.

  If you cannot upgrade, either of the following prevents the overwrite:

  - Stop the primary key being written from the import file.  Either omit it from the resource using the
    :attr:`~import_export.options.ResourceOptions.fields` or :attr:`~import_export.options.ResourceOptions.exclude`
    options (see :ref:`declare_fields`), or :ref:`declare it explicitly<field_declaration>` with ``readonly=True``.
    This is not possible if the primary key is one of your ``import_id_fields``.
  - Set :attr:`~import_export.options.ResourceOptions.clean_model_instances` to ``True`` so the collision is reported
    as a validation error before the row is saved.

v4.2
----

* When exporting via :ref:`admin action<export_via_admin_action>`, the queryset is now filtered on
  :meth:`~import_export.admin.ExportMixin.get_queryset` instead of the Model's default queryset.
  This should have no impact on existing implementations.

  This change also made :meth:`~import_export.admin.ExportMixin.get_valid_export_item_pks` obsolete, as the
  ModelAdmin's :meth:`~import_export.admin.ExportMixin.get_export_queryset`, or
  ModelAdmin's get_queryset can be used instead.
  The :meth:`~import_export.admin.ExportMixin.get_valid_export_item_pks` method is now deprecated.

  See `PR 1890 <https://github.com/django-import-export/django-import-export/issues/1890>`_.

* Removed internal method ``_get_enabled_export_fields()`` in favour of passing the selected fields list as a
  new parameter to :meth:`~import_export.resources.Resource.export_resource` and
  :meth:`~import_export.resources.Resource.get_export_headers`.

* Hide the "Resource" form when it only has one option, to avoid potentially confusing text in the interface like
  "Resource: BookResource". To undo this change, use a form subclass that changes the field’s widget to a
  ``django.forms.Select``.  See `1908 <https://github.com/django-import-export/django-import-export/issues/1908>`_

*  `tablib <https://github.com/jazzband/tablib>`_ has been upgraded from v3.5.0 to 3.6.1.
   This upgrade removes tablib's dependency on `MarkupPy <https://github.com/jazzband/tablib/pull/554>`_ in favour
   of ``ElementTree``.  If you export to HTML, then this change may affect your output format, particularly if you have
   already escaped HTML characters in the text.

   See `issue 1627 <https://github.com/django-import-export/django-import-export/issues/1627>`_.

Breaking changes
^^^^^^^^^^^^^^^^

* This release fixes a regression introduced in v4. From v4.2, numeric, boolean and date/time widgets are written as
  native values to spreadsheet formats (ODS, XLS, XLSX).  This was the default behavior in v3.
  See :ref:`documentation<modify_render_return_type>`.

  This means that the ``coerce_to_string`` value which is passed to :class:`~import_export.widgets.Widget` is now
  ignored if you are exporting to a spreadsheet format from the Admin interface.

  If you have subclassed ``Widget``, ``Field`` or ``Resource``, then you may need to adjust your code to include
  the ``**kwargs`` param as follows:

.. list-table::
   :header-rows: 1

   * - Previous
     - New

   * - ``Widget.render(self, value, obj=None)``
     - ``Widget.render(self, value, obj=None, **kwargs)``

   * - ``Field.export(self, instance)``
     - ``Field.export(self, instance, **kwargs)``

   * - ``Resource.export_field(self, field, instance)``
     - ``Resource.export_field(self, field, instance, **kwargs)``

   * - ``Resource.export_resource(self, instance, selected_fields=None)``
     - ``Resource.export_resource(self, instance, selected_fields=None, **kwargs)``

v4.1
----

The ``Resource.get_fields()`` method is no longer called within the package and has been deprecated.
If you have overridden this method then it should be removed.

v4.0
----

v4 introduces significant updates to import-export.  We have taken the opportunity to introduce
breaking changes in order to fix some long-standing issues.

Refer to the :doc:`changelog<changelog>` for more information. Please ensure you test
thoroughly before deploying v4 to production.

This guide describes the major changes and how to upgrade.

Installation
^^^^^^^^^^^^

We have modified installation methods to allow for optional dependencies.
This means that you have to explicitly declare dependencies when installing import-export.

If you are not sure, or want to preserve the pre-v4 behaviour, then ensure that
import-export is installed as follows (either in your requirements file or during
installation)::

  django-import-export[all]

Functional changes
^^^^^^^^^^^^^^^^^^

CharWidget
""""""""""

Constructor arguments are dynamically set during instantiation based on the properties of the underlying Django
db CharField.  If the db field has `blank <https://docs.djangoproject.com/en/stable/ref/models/fields/#blank>`_
set to True, then incoming values of empty strings or null are stored as empty strings.
See :class:`~import_export.widgets.CharWidget`.

:meth:`~import_export.widgets.CharWidget.clean` will now return a string type as the default.
The ``coerce_to_string`` option introduced in v3 is no longer used in this method.

Validation error messages
"""""""""""""""""""""""""

The following widgets have had validation error messages updated:

* :class:`~import_export.widgets.DateWidget`
* :class:`~import_export.widgets.TimeWidget`
* :class:`~import_export.widgets.DateTimeWidget`
* :class:`~import_export.widgets.DurationWidget`

Export format
"""""""""""""

We have standardized the export output which is returned from
:meth:`~import_export.widgets.Widget.render`.

Prior to v4, the export format returned from ``render()`` varied between Widget implementations.
In v4, return values are rendered as strings by default (where applicable), with
``None`` values returned as empty strings.  Widget params can modify this behavior.

This causes a change when exporting to Excel.  In v3, certain fields, such as numeric values, were rendered as their
native type.  In v4, all fields are now rendered as strings.  To preserve the v3 behavior when exporting to Excel,
set the ``coerce_to_string`` param to ``False``.  See :ref:`documentation<modify_render_return_type>`.

:doc:`Widget API documentation<api_widgets>`.

Export field order
""""""""""""""""""

The ordering rules for exported fields has been standardized. See :ref:`documentation<field_ordering>`.

Error output
""""""""""""

If the ``raise_errors`` parameter of :meth:`~import_export.resources.Resource.import_data` is ``True``, then an instance
of :class:`~import_export.exceptions.ImportError` is raised.  This exception wraps the underlying exception.

See `this PR <https://github.com/django-import-export/django-import-export/issues/1729>`_.

Check ``import_id_fields``
""""""""""""""""""""""""""

Prior to v4 we had numerous issues where users were confused when imports failed due to declared ``import_id_fields``
not being present in the dataset.  We added functionality in v4 to check for this and to raise a clearer error message.

In some use-cases, it is a requirement that ``import_id_fields`` are not in the dataset, and are generated dynamically.
If this affects your implementation, start with the documentation :ref:`here<import_id_fields_error_on_import>`.

Deprecations
^^^^^^^^^^^^

* The ``obj`` param passed to :meth:`~import_export.widgets.Widget.render` is deprecated.
  The :meth:`~import_export.widgets.Widget.render` method should not need to have a reference to
  model instance.
  The call to :meth:`~import_export.widgets.Widget.render` from :meth:`~import_export.fields.Field.export` has been removed.

* Use of ``ExportViewFormMixin`` is deprecated.  See `this issue <https://github.com/django-import-export/django-import-export/issues/1666>`_.

* See :ref:`renamed_methods`.

* In the Admin UI, the declaration of ``resource_class`` is replaced by ``resource_classes``::

      class BookAdmin(ImportExportModelAdmin):
        # remove this line
        # resource_class = BookResource
        # replace with this
        resource_classes = [BookResource]

Admin UI
^^^^^^^^

LogEntry
""""""""

``LogEntry`` instances are created during import for creates, updates and deletes.
The functionality to store ``LogEntry`` has changed in v4 in order to address a deprecation in Django 5.
For this to work correctly, deleted instances are now always copied and retained in each
:class:`~import_export.results.RowResult` so that they can be recorded in each ``LogEntry``.

This only occurs for delete operations initiated from the Admin UI.

Export action
"""""""""""""

The export action has been updated to include the export workflow.  Prior to v4, it was possible to select export
selected items using an export admin action.  However this meant that the export workflow was skipped and it was not
possible to select the export resource.  This has been fixed in v4 so that export workflow is now present when
exporting via the Admin UI action.  For more information see :ref:`export documentation<export_via_admin_action>`.

Export selected fields
""""""""""""""""""""""

The :ref:`export 'confirm' page<export_confirm>` now includes selectable fields for export.
If you wish to revert to the previous (v3) version of the export confirm screen, add a
:attr:`~import_export.admin.ExportMixin.export_form_class` declaration to your Admin class subclass, for example::

  class BookAdmin(ImportExportModelAdmin):
    export_form_class = ExportForm

Success message
"""""""""""""""

The success message shown on successful import has been updated to include the number of 'deleted' and 'skipped' rows.
See `this PR <https://github.com/django-import-export/django-import-export/issues/1691>`_.

Import error messages
"""""""""""""""""""""

The default error message for import errors has been modified to simplify the format.
Error messages now contain the error message only by default.  The row and traceback are not presented.

The original format can be restored by setting :attr:`~import_export.admin.ImportMixin.import_error_display` on the
Admin class definition.  For example::

  class BookAdmin(ImportExportModelAdmin):
    import_error_display = ("message", "row", "traceback")


See `this issue <https://github.com/django-import-export/django-import-export/issues/1724>`_.

API changes
^^^^^^^^^^^

v4 of import-export contains a number of changes to the API.  These changes are summarized in the table below.
Refer to
`this PR <https://github.com/django-import-export/django-import-export/pull/1641/>`_ for detailed information.

If you have customized import-export by overriding methods, then you may have to modify your installation before
working with v4.

If you have not overridden any methods then you should not be affected by these changes and no changes to your code
should be necessary.

The API changes include changes to method arguments, although some method names have changed.

Methods which process row data have been updated so that method args are standardized.
This has been done to resolve inconsistency issues where the parameters differed between method calls, and to allow
easier extensibility.

:class:`import_export.resources.Resource`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

.. _renamed_methods:

Renamed methods
"""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``import_obj(self, obj, data, dry_run, **kwargs)``
     - ``import_instance(self, instance, row, **kwargs)``
     -  * ``obj`` param renamed to ``instance``
        * ``data`` param renamed to ``row``
        * ``dry_run`` param now in ``kwargs``

   * - ``after_import_instance(self, instance, new, row_number=None, **kwargs)``
     - ``after_init_instance(self, instance, new, row, **kwargs)``
     -  * ``row`` added as mandatory arg
        * ``row_number`` now in ``kwargs``

Parameter changes
"""""""""""""""""

This section describes methods in which the parameters have changed.

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``before_import(self, dataset, using_transactions, dry_run, **kwargs)``
     - ``before_import(self, dataset, **kwargs)``
     -  * ``using_transactions`` param now in ``kwargs``
        * ``dry_run`` param now in ``kwargs``

   * - ``after_import(self, dataset, result, using_transactions, dry_run, **kwargs)``
     - ``after_import(self, dataset, result, **kwargs)``
     -  * ``using_transactions`` param now in ``kwargs``
        * ``dry_run`` param now in ``kwargs``

   * - ``before_import_row(self, row, row_number=None, **kwargs)``
     - ``before_import_row(self, row, **kwargs)``
     - * ``row_number`` now in ``kwargs``

   * - ``after_import_row(self, row, row_result, row_number=None, **kwargs)``
     - ``after_import_row(self, row, row_result, **kwargs)``
     - * ``row_number`` now in ``kwargs``

   * - ``import_row(self, row, instance_loader, using_transactions=True, dry_run=False, **kwargs)``
     - ``import_row(self, row, instance_loader, **kwargs)``
     - * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``save_instance(self, instance, is_create, using_transactions=True, dry_run=False)``
     - ``save_instance(self, instance, is_create, row, **kwargs)``
     - * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``
       * ``row`` added as mandatory arg

   * - ``save_m2m(self, obj, data, using_transactions, dry_run)``
     - ``save_m2m(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``obj`` renamed to ``instance``
       * ``data`` renamed to ``row``
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``before_save_instance(self, instance, using_transactions, dry_run)``
     - ``before_save_instance(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``after_save_instance(self, instance, using_transactions, dry_run)``
     - ``after_save_instance(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``delete_instance(self, instance, using_transactions=True, dry_run=False)``
     - ``delete_instance(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``before_delete_instance(self, instance, dry_run)``
     - ``before_delete_instance(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``after_delete_instance(self, instance, dry_run)``
     - ``after_delete_instance(self, instance, row, **kwargs)``
     - * ``row`` added as mandatory arg
       * ``dry_run`` param now in ``kwargs``
       * ``using_transactions`` param now in ``kwargs``

   * - ``import_field(self, field, obj, data, is_m2m=False, **kwargs)``
     - ``import_field(self, field, instance, row, is_m2m=False, **kwargs):``
     - * ``obj`` renamed to ``instance``
       * ``data`` renamed to ``row``

   * - ``before_export(self, queryset, *args, **kwargs)``
     - ``before_export(self, queryset, **kwargs)``
     - * unused ``*args`` list removed

   * - ``after_export(self, queryset, data, *args, **kwargs)``
     - ``after_export(self, queryset, dataset, **kwargs)``
     - * unused ``*args`` list removed
       * ``data`` renamed to ``dataset``

   * - ``filter_export(self, queryset, *args, **kwargs)``
     - ``filter_export(self, queryset, **kwargs)``
     - * unused ``*args`` list removed

   * - ``export_field(self, field, obj)``
     - ``export_field(self, field, instance)``
     - * ``obj`` renamed to ``instance``

   * - ``export_resource(self, obj)``
     - ``export_resource(self, instance, fields=None)``
     - * ``obj`` renamed to ``instance``
       * ``fields`` passed as kwarg

   * - ``export(self, *args, queryset=None, **kwargs)``
     - ``export(self, queryset=None, **kwargs)``
     - * unused ``*args`` list removed

   * - ``get_export_headers(self)``
     - ``get_export_headers(self, fields=None)``
     - * ``fields`` passed as kwarg


:class:`import_export.mixins.BaseImportExportMixin`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Parameter changes
"""""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``get_resource_classes(self)``
     - ``get_resource_classes(self, request)``
     -  * Added ``request`` param

   * - ``get_resource_kwargs(self, request, *args, **kwargs)``
     - ``get_resource_kwargs(self, request, **kwargs)``
     -  * unused ``*args`` list removed

:class:`import_export.mixins.BaseImportMixin`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Parameter changes
"""""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``get_import_resource_kwargs(self, request, *args, **kwargs)``
     - ``get_import_resource_kwargs(self, request, **kwargs)``
     -  * unused ``*args`` list removed

   * - ``get_import_resource_classes(self)``
     - ``get_import_resource_classes(self, request)``
     -  * Added ``request`` param

   * - ``choose_import_resource_class(self, form)``
     - ``choose_import_resource_class(self, form, request)``
     -  * Added ``request`` param

:class:`import_export.mixins.BaseExportMixin`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Parameter changes
"""""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``get_export_resource_classes(self)``
     - ``get_export_resource_classes(self, request)``
     -  * Added ``request`` param

   * - ``get_export_resource_kwargs(self, request, *args, **kwargs)``
     - ``get_export_resource_kwargs(self, request, **kwargs)``
     -  * unused ``*args`` list removed

   * - ``get_data_for_export(self, request, queryset, *args, **kwargs)``
     - ``get_data_for_export(self, request, queryset, **kwargs)``
     -  * unused ``*args`` list removed

   * - ``choose_export_resource_class(self, form)``
     - ``choose_export_resource_class(self, form, request)``
     -  * Added ``request`` param


:class:`import_export.fields.Field`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Parameter changes
"""""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``clean(self, data, **kwargs)``
     - ``clean(self, row, **kwargs)``
     - * ``data`` renamed to ``row``

   * - ``get_value(self, instance)``
     - ``get_value(self, obj)``
     - * ``obj`` renamed to ``instance``

   * - ``save(self, obj, data, is_m2m=False, **kwargs)``
     - ``save(self, instance, row, is_m2m=False, **kwargs)``
     - * ``obj`` renamed to ``instance``
       * ``data`` renamed to ``row``

   * - ``export(self, obj)``
     - ``export(self, instance)``
     - * ``obj`` renamed to ``instance``


:class:`import_export.forms.ImportExportFormBase`
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

If you have subclassed one of the :mod:`~import_export.forms` then you may need to
modify the parameters passed to constructors.

The ``input_format`` field of :class:`~import_export.forms.ImportForm` has been moved to the parent class
(:class:`~import_export.forms.ImportExportFormBase`) and renamed to ``format``.

The ``file_format`` field of :class:`~import_export.forms.ExportForm` has been removed and is now replaced by
:attr:`~import_export.forms.ImportExportFormBase.format`.

Parameter changes
"""""""""""""""""

.. list-table::
   :header-rows: 1

   * - Previous
     - New
     - Summary

   * - ``__init__(self, *args, resources=None, **kwargs)``
     - ``__init__(self, formats, resources, **kwargs)``
     - * ``formats`` added as a mandatory arg
       * ``resources`` added as a mandatory arg
       * unused ``*args`` list removed
