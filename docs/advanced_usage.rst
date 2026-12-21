==============
Advanced usage
==============

Customize resource options
==========================

By default :class:`~import_export.resources.ModelResource` introspects model
fields and creates :class:`~import_export.fields.Field` attributes with an
appropriate :class:`~import_export.widgets.Widget` for each field.

Fields are generated automatically by introspection on the declared model class.  The field defines the relationship
between the resource we are importing (for example, a csv row) and the instance we want to update.  Typically, the row
data will map onto a single model instance.  The row data will be set onto model instance attributes (including instance
relations) during the import process.

In a simple case, the name of the row headers will map exactly onto the names of the model attributes, and the import
process will handle this mapping.  In more complex cases, model attributes and row headers may differ, and we will need
to declare explicitly declare this mapping. See :ref:`field_declaration` for more information.

.. _declare_fields:

Declare fields
--------------

You can optionally use the ``fields`` declaration to affect which fields are handled during import / export.

To affect which model fields will be included in a resource, use the ``fields`` option to whitelist fields::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            fields = ('id', 'name', 'price',)

Or the ``exclude`` option to blacklist fields::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            exclude = ('imported', )

If both ``fields`` and ``exclude`` are declared, the ``fields`` declaration takes precedence, and ``exclude`` is
ignored.

.. _field_ordering:

Field ordering
--------------

When importing or exporting, the ordering defined by ``fields`` is used, however an explicit order for importing or
exporting fields can be set using the either the ``import_order`` or ``export_order`` options::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            fields = ('id', 'name', 'author', 'price',)
            import_order = ('id', 'price',)
            export_order = ('id', 'price', 'author', 'name')

The precedence for the order of fields for import / export is defined as follows:

  * ``import_order`` or ``export_order`` (if defined)
  * ``fields`` (if defined)
  * The order derived from the underlying model instance.

Where ``import_order`` or ``export_order`` contains a subset of ``fields`` then the ``import_order`` and
``export_order`` fields will be processed first.

If no ``fields``, ``import_order`` or ``export_order`` is defined then fields are created via introspection of the model
class.  The order of declared fields in the model instance is preserved, and any non-model fields are last in the
ordering.

Model relations
---------------

When defining :class:`~import_export.resources.ModelResource` fields it is possible to follow model relationships::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            fields = ('author__name',)

This example declares that the ``Author.name`` value (which has a foreign key relation to ``Book``) will appear in the
export.

Declaring the relationship using this syntax means the following:

  * The field will be skipped when importing data. To understand how to import model relations, see
    :ref:`import_model_relations`.

  * The default string value of the field will be exported. To have full control over the format of the export,
    see :ref:`field_declaration`.

.. _field_declaration:

Explicit field declaration
--------------------------

We can declare fields explicitly to give us more control over the relationship between the row and the model attribute.
In the example below, we use the ``attribute`` kwarg to define the model attribute, and ``column_name`` to define the
column name (i.e. row header)::

    from import_export.fields import Field

    class BookResource(resources.ModelResource):
        published_field = Field(attribute='published', column_name='published_date')

        class Meta:
            model = Book

The ``attribute`` parameter is optional, and if omitted it means that:

  1. The field will be ignored during import.

  2. The field will be present during export, but will have an empty value unless a
     :ref:`dehydrate<advanced_data_manipulation_on_export>` method is defined.

If using the ``fields`` attribute to :ref:`declare fields<field_declaration>` then the declared resource attribute
name must appear in the ``fields`` list::

    class BookResource(ModelResource):
        published_field = Field(attribute='published', column_name='published_date')

        class Meta:
            fields = ("published_field",)
            model = Book

.. seealso::

    :doc:`/api_fields`
        Available field types and options.

    :ref:`field_widgets`

.. _field_widgets:

Field widgets
=============

A widget is an object associated with each field declaration.  The widget has two roles:

1. Transform the raw import data into a python object which is associated with the instance (see :meth:`.clean`).
2. Export persisted data into a suitable export format (see :meth:`.render`).

There are widgets associated with character data, numeric values, dates, foreign keys.  You can also define your own
widget and associate it with the field.

A :class:`~import_export.resources.ModelResource` creates fields with a default widget for a given field type via
introspection.  If the widget should be initialized with different arguments, this can be done via an explicit
declaration or via the widgets dict.

For example, the ``published`` field is overridden to use a different date format. This format will be used both for
importing and exporting resource::

    class BookResource(resources.ModelResource):
        published = Field(attribute='published', column_name='published_date',
            widget=DateWidget(format='%d.%m.%Y'))

        class Meta:
            model = Book

Alternatively, widget parameters can be overridden using the widgets dict declaration::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            widgets = {
                'published': {'format': '%d.%m.%Y'},
            }

Declaring fields may affect the export order of the fields.  If this is an issue, you can declare the
:attr:`~import_export.options.ResourceOptions.export_order` attribute. See :ref:`field_ordering`.

.. _modify_render_return_type:

Modify :meth:`.render` return type
----------------------------------

By default, :meth:`.render` will return a string type for export.  There may be use cases where a native type is
required from export.  If so, you can use the ``coerce_to_string`` parameter if the widget supports it.

By default, ``coerce_to_string`` is ``True``, but if you set this to ``False``, then the native type will be returned
during export::

    class BookResource(resources.ModelResource):
        published = Field(widget=DateWidget(coerce_to_string=False))

        class Meta:
            model = Book

If exporting via the Admin interface, the export logic will detect if exporting to either XLSX, XLS or ODS format,
and will set native types for *Numeric*, *Boolean* and *Date* values.  This means that the ``coerce_to_string`` value
will be ignored and the native types will be returned.  This is because in most use-cases the native type will be
expected in the exported format.  If you need to modify this behavior and enforce string types in "binary" file formats
then the only way to do this is to override the widget ``render()`` method.

.. note::

    A native datetime cell cannot store a UTC offset.  When ``USE_TZ`` is enabled, datetimes are exported in these
    formats as local times in the current time zone, with the offset removed, and are interpreted in the current time
    zone again on import.  A local time which occurs twice when clocks go back (for example ``01:30`` on the last
    Sunday of October in ``Europe/London``) is always read as the first occurrence, so a value from the second
    occurrence is imported an hour early.  The same applies to text formats when the widget ``format`` has no offset.
    If this matters for your data, export to a text format such as CSV using a widget ``format`` which includes the
    offset (``%z``), or use a time zone without daylight saving changes, such as UTC.

.. seealso::

    :doc:`/api_widgets`
        Available widget types and options.

Custom workflow based on import values
--------------------------------------

You can extend the import process to add workflow based on changes to persisted model instances.

For example, suppose you are importing a list of books and you require additional workflow on the date of publication.
In this example, we assume there is an existing unpublished book instance which has a null 'published' field.

There will be a one-off operation to take place on the date of publication, which will be identified by the presence of
the 'published' field in the import file.

To achieve this, we need to test the existing value taken from the persisted instance (i.e. prior to import
changes) against the incoming value on the updated instance.
Both ``instance`` and ``original`` are attributes of :class:`~import_export.results.RowResult`.

You can override the :meth:`~import_export.resources.Resource.after_import_row` method to check if the
value changes::

  class BookResource(resources.ModelResource):

    def after_import_row(self, row, row_result, **kwargs):
        if getattr(row_result.original, "published") is None \
            and getattr(row_result.instance, "published") is not None:
            # import value is different from stored value.
            # exec custom workflow...

    class Meta:
        model = Book
        store_instance = True

.. note::

  * The ``original`` attribute will be null if :attr:`~import_export.options.ResourceOptions.skip_diff` is True.
  * The ``instance`` attribute will be null if :attr:`~import_export.options.ResourceOptions.store_instance` is False.

.. _using_modelresource_factory:

Using modelresource_factory
==========================

The :func:`~import_export.resources.modelresource_factory` function dynamically creates
``ModelResource`` classes for you. This is useful for creating resources without writing
custom classes.

Basic usage
-----------

Create a simple resource for export::

    >>> from import_export import resources
    >>> from core.models import Book
    >>> BookResource = resources.modelresource_factory(
    ...     model=Book,
    ...     meta_options={'fields': ('id', 'name', 'author')}
    ... )
    >>>
    >>> # Export data
    >>> dataset = BookResource().export()
    >>> print(dataset.csv)
    id,name,author
    1,Some book,1

Import data with custom configuration::

    >>> from import_export import resources
    >>> from core.models import Book
    >>> # Create a resource for import with specific fields
    >>> ImportResource = resources.modelresource_factory(
    ...     model=Book,
    ...     meta_options={
    ...         'fields': ('name', 'author_email'),
    ...         'import_id_fields': ('name',)
    ...     }
    ... )
    >>>
    >>> # Import data
    >>> dataset = tablib.Dataset(['New Book', 'author@example.com'], headers=['name', 'author_email'])
    >>> result = ImportResource().import_data(dataset)
    >>> print(result.has_errors())
    False

Adding custom fields
-------------------

You can add custom fields and dehydrate methods::

    >>> from import_export import resources, fields
    >>> from core.models import Book
    >>> BookResource = resources.modelresource_factory(
    ...     model=Book,
    ...     meta_options={'fields': ('id', 'name', 'custom_title')},
    ...     custom_fields={
    ...         'custom_title': fields.Field(column_name='Custom Title', readonly=True)
    ...     },
    ...     dehydrate_methods={
    ...         'custom_title': lambda obj: f"{obj.name} by {obj.author.name if obj.author else 'Unknown'}"
    ...     }
    ... )
    >>>
    >>> dataset = BookResource().export()
    >>> print(dataset.csv)
    id,name,custom_title
    1,Some book,Some book by Author Name

Validation during import
========================

The import process will include basic validation during import.  This validation can be customized or extended if
required.

The import process distinguishes between:

#. Validation errors which arise when failing to parse import data correctly.

#. General exceptions which arise during processing.

Errors are retained as :class:`~import_export.results.Error` instances in each :class:`~import_export.results.RowResult`
instance, which is stored in the single :class:`~import_export.results.Result` instance which is returned from the
import process.

The :meth:`~import_export.resources.Resource.import_data` method takes optional parameters which can be used to
customize the handling of errors.  Refer to the method documentation for specific details.

Validation Errors
-----------------

During import of a row, each field is iterated and any `ValueError <https://docs.python.org/3/library/exceptions.html#ValueError/>`_
errors raised by Widgets are stored in an instance of Django's
`ValidationError <https://docs.djangoproject.com/en/stable/ref/forms/validation/>`_.

Validation errors are retained within the :attr:`~import_export.results.Result.invalid_rows` list as a
:class:`~import_export.results.InvalidRow` instance.

If importing programmatically, you can set the ``raise_errors`` parameter of :meth:`~import_export.resources.Resource.import_data`
to ``True``, which will mean the process will exit at the first row which has errors::

    rows = [
        (1, 'Lord of the Rings', '1996-01-01'),
        (2, 'The Hobbit', '1996-01-02x'),
    ]
    dataset = tablib.Dataset(*rows, headers=['id', 'name', 'published'])
    resource = BookResource()
    self.resource.import_data(self.dataset, raise_errors=True)

The above process will exit with a row number and error (formatted for clarity)::

  ImportError: 2: {'published': ['Value could not be parsed using defined date formats.']}
    (OrderedDict({'id': 2, 'name': 'The Hobbit', 'published': 'x'}))

To iterate over all validation errors produced from an import, pass ``False`` to ``raise_errors``::

    result = self.resource.import_data(self.dataset, raise_errors=False)
    for row in result.invalid_rows:
        print(f"--- row {row.number} ---")
        for field, error in row.error.error_dict.items():
            print(f"{field}: {error} ({row.values})")

If using the :ref:`Admin UI<admin-integration>`, errors are presented to the user during import (see below).

Generic Errors
--------------

Generic errors are raised during import for cases which are not validation errors.
For example, generic errors are usually raised at the point the model instance is saved, such as attempt to save a float
to a int field.  Because generic errors are raised from a lower point in the stack, it is not always possible to
identify which field caused the error.

Generic errors are retained within the :attr:`~import_export.results.Result.error_rows` list as a
:class:`~import_export.results.ErrorRow` instance.

The ``raise_errors`` parameter can be used during programmatic import to halt the import at the first error::

    rows = [
        (1, 'Lord of the Rings', '999'),
        (2, 'The Hobbit', 'x'),
    ]
    dataset = tablib.Dataset(*rows, headers=['id', 'name', 'price'])
    resource = BookResource()
    result = resource.import_data(
        dataset,
        raise_errors=True
    )

The above process will exit with a row number and error (formatted for clarity)::

  ImportError: 1: [<class 'decimal.ConversionSyntax'>]
    (OrderedDict({'id': 1, 'name': 'Lord of the Rings', 'price': '1x'}))

To iterate over all generic errors produced from an import, pass ``False`` to ``raise_errors``::

    result = self.resource.import_data(self.dataset, raise_errors=False)
    for row in result.error_rows:
        print(f"--- row {row.number} ---")
        for field, error in row.error.error_dict.items():
            print(f"{field}: {error} ({error.row})")


.. note::

  `full_clean() <https://docs.djangoproject.com/en/stable/ref/models/instances/#django.db.models.Model.full_clean>`_
  is only called on the model instance if the Resource option
  :attr:`~import_export.options.ResourceOptions.clean_model_instances` is enabled.

Field level validation
----------------------

Validation of input can be performed during import by a widget's :meth:`~import_export.widgets.Widget.clean` method by
raising a `ValueError <https://docs.python.org/3/library/exceptions.html#ValueError/>`_.
Consult the :doc:`widget documentation </api_widgets>` for more information.

You can supply your own field level validation by overriding :meth:`~import_export.widgets.Widget.clean`, for example::

  class PositiveIntegerWidget(IntegerWidget):
    """Returns a positive integer value"""

    def clean(self, value, row=None, **kwargs):
        val = super().clean(value, row=row, **kwargs)
        if val < 0:
            raise ValueError("value must be positive")
        return val

Field level errors will be presented in the :ref:`Admin UI<admin-integration>`, for example:

.. figure:: _static/images/date-widget-validation-error.png

  A screenshot showing a field specific error.

Instance level validation
-------------------------

You can optionally configure import-export to perform model instance validation during import by enabling the
:attr:`~import_export.options.ResourceOptions.clean_model_instances` attribute.

You can override the
`full_clean() <https://docs.djangoproject.com/en/stable/ref/models/instances/#django.db.models.Model.full_clean>`_
method to provide extra validation, either at field or instance level::

    class Book(models.Model):

        def full_clean(self, exclude=None, validate_unique=True):
            super().full_clean(exclude, validate_unique)

            # non field specific validation
            if self.published < date(1900, 1, 1):
                raise ValidationError("book is out of print")

            # field specific validation
            if self.name == "Ulysses":
                raise ValidationError({"name": "book has been banned"})

.. figure:: _static/images/non-field-specific-validation-error.png

  A screenshot showing a non field specific error.

Customize error handling
------------------------

You are free to subclass or replace the classes defined in :mod:`~import_export.results`.  Override any or all of the
following hooks to customize error handling:

* :meth:`~import_export.resources.Resource.get_result_class`
* :meth:`~import_export.resources.Resource.get_row_result_class`
* :meth:`~import_export.resources.Resource.get_error_result_class`

.. _import_model_relations:

Importing model relations
=========================

If you are importing data for a model instance which has a foreign key relationship to another model then import-export
can handle the lookup and linking to the related model.

Foreign Key relations
---------------------

``ForeignKeyWidget`` allows you to declare a reference to a related model.  For example, if we are importing a 'book'
csv file, then we can have a single field which references an author by name.

::

  id,title,author
  1,The Hobbit, J. R. R. Tolkien

We would have to declare our ``BookResource`` to use the author name as the foreign key reference::

        from import_export import fields
        from import_export.widgets import ForeignKeyWidget

        class BookResource(resources.ModelResource):
            author = fields.Field(
                column_name='author',
                attribute='author',
                widget=ForeignKeyWidget(Author, field='name'))

            class Meta:
                model = Book
                fields = ('author',)

By default, ``ForeignKeyWidget`` will use 'pk' as the lookup field, hence we have to pass 'name' as the lookup field.
This relies on 'name' being a unique identifier for the related model instance, meaning that a lookup on the related
table using the field value will return exactly one result.

This is implemented as a ``Model.objects.get()`` query, so if the instance in not uniquely identifiable based on the
given arg, then the import process will raise either ``DoesNotExist`` or ``MultipleObjectsReturned`` errors.

See also :ref:`creating-non-existent-relations`.

Refer to the :class:`~.ForeignKeyWidget` documentation for more detailed information.
If importing large datasets, see the notes in :ref:`foreign_key_widget_performance`
and consider using :class:`~.CachedForeignKeyWidget`

.. note::

    If you are exporting a field which uses ``ForeignKeyWidget`` then the default formatting for the field will be
    applied.
    If you need better control over the format of the exported value (for example, formatting a date), then use a
    :ref:`dehydrate<advanced_data_manipulation_on_export>` method or create a subclass of ``ForeignKeyWidget``.
    Override :meth:`~import_export.widgets.Widget.render` to create custom formatting of output.

Many-to-many relations
----------------------

``ManyToManyWidget`` allows you to import m2m references.  For example, we can import associated categories with our
book import.  The categories refer to existing data in a ``Category`` table, and are uniquely referenced by category
name.  We use the pipe separator in the import file, which means we have to declare this in the ``ManyToManyWidget``
declaration.

::

  id,title,categories
  1,The Hobbit,Fantasy|Classic|Movies

::

    class BookResource(resources.ModelResource):
        categories = fields.Field(
            column_name='categories',
            attribute='categories',
            widget=widgets.ManyToManyWidget(Category, field='name', separator='|')
        )

        class Meta:
            model = Book

.. _related_model_as_string:

Referencing the related model by name
-------------------------------------

``ForeignKeyWidget``, ``CachedForeignKeyWidget`` and ``ManyToManyWidget`` accept the related model either as a model
class or as an ``"app_label.ModelName"`` string, which can be used to avoid circular imports between apps.  A
string is resolved via the app registry when the widget is created, or, if the registry is not yet ready at that
point, the first time the widget needs the model.  Only the dotted
``"app_label.ModelName"`` form is supported, not the bare ``"ModelName"`` form accepted by Django's ``ForeignKey``::

    class BookResource(resources.ModelResource):
        author = fields.Field(
            column_name='author',
            attribute='author',
            widget=widgets.ForeignKeyWidget('core.Author', field='name'))

        categories = fields.Field(
            column_name='categories',
            attribute='categories',
            widget=widgets.ManyToManyWidget('core.Category', field='name', separator='|'))

        class Meta:
            model = 'core.Book'

As shown above, the ``Meta.model`` attribute of a resource may also be given as an ``"app_label.ModelName"`` string.
Note that ``Meta.model`` is resolved when the resource class is created, not lazily.

.. _creating-non-existent-relations:

Creating non-existent relations
-------------------------------

The examples above rely on the relation data being present prior to the import.  It is a common use-case to create the
data if it does not already exist.  A simple way to achieve this is to override the ``ForeignKeyWidget``
:meth:`~import_export.widgets.ForeignKeyWidget.clean` method::

    class AuthorForeignKeyWidget(ForeignKeyWidget):
        def clean(self, value, row=None, **kwargs):
            try:
                val = super().clean(value)
            except Author.DoesNotExist:
                val = Author.objects.create(name=row['author'])
            return val

Now you will need to declare the widget in the Resource::

    class BookResource(resources.ModelResource):

        author = fields.Field(
            attribute="author",
            column_name="author",
            widget=AuthorForeignKeyWidget(Author, "name")
        )

        class Meta:
            model = Book

The code above can be adapted to handle m2m relationships, see
`this thread <https://github.com/django-import-export/django-import-export/issues/318#issuecomment-861813245>`_.

Customize relation lookup
-------------------------

The ``ForeignKeyWidget`` and ``ManyToManyWidget`` widgets will look for relations by searching the entire relation
table for the imported value.  This is implemented in the :meth:`~import_export.widgets.ForeignKeyWidget.get_queryset`
method.  For example, for an ``Author`` relation, the lookup calls ``Author.objects.all()``.

In some cases, you may want to customize this behaviour, and it can be a requirement to pass dynamic values in.
For example, suppose we want to look up authors associated with a certain publisher id.  We can achieve this by passing
the publisher id into the ``Resource`` constructor, which can then be passed to the widget::


    class BookResource(resources.ModelResource):

        def __init__(self, publisher_id):
            super().__init__()
            self.fields["author"] = fields.Field(
                attribute="author",
                column_name="author",
                widget=AuthorForeignKeyWidget(publisher_id),
            )

The corresponding ``ForeignKeyWidget`` subclass::

    class AuthorForeignKeyWidget(ForeignKeyWidget):
        model = Author
        field = 'name'

        def __init__(self, publisher_id, **kwargs):
            super().__init__(self.model, field=self.field, **kwargs)
            self.publisher_id = publisher_id

        def get_queryset(self, value, row, *args, **kwargs):
            return self.model.objects.filter(publisher_id=self.publisher_id)

Then if the import was being called from another module, we would pass the ``publisher_id`` into the Resource::

    >>> resource = BookResource(publisher_id=1)

If you need to pass dynamic values to the Resource when importing via the Admin UI, refer to
See :ref:`dynamically_set_resource_values`.

Django Natural Keys
-------------------

The ``ForeignKeyWidget`` also supports using Django's natural key functions. A
manager class with the ``get_by_natural_key`` function is required for importing
foreign key relationships by the field model's natural key, and the model must
have a ``natural_key`` function that can be serialized as a JSON list in order to
export data.

The primary utility for natural key functionality is to enable exporting data
that can be imported into other Django environments with different numerical
primary key sequences. The natural key functionality enables handling more
complex data than specifying either a single field or the PK.

The example below illustrates how to create a field on the ``BookResource`` that
imports and exports its author relationships using the natural key functions
on the ``Author`` model and modelmanager.

The resource _meta option ``use_natural_foreign_keys`` enables this setting
for all Models that support it.

::

    from import_export.fields import Field
    from import_export.widgets import ForeignKeyWidget

    class AuthorManager(models.Manager):

        def get_by_natural_key(self, name):
            return self.get(name=name)

    class Author(models.Model):

        objects = AuthorManager()

        name = models.CharField(max_length=100)
        birthday = models.DateTimeField(auto_now_add=True)

        def natural_key(self):
            return (self.name,)

    # Only the author field uses natural foreign keys.
    class BookResource(resources.ModelResource):

        author = Field(
            column_name = "author",
            attribute = "author",
            widget = ForeignKeyWidget(Author, use_natural_foreign_keys=True)
        )

        class Meta:
            model = Book

    # All widgets with foreign key functions use them.
    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            use_natural_foreign_keys = True

Read more at `Django Serialization <https://docs.djangoproject.com/en/stable/topics/serialization/>`_.

Create or update model instances
================================

When you are importing a file using import-export, the file is processed row by row. For each row, the
import process is going to test whether the row corresponds to an existing stored instance, or whether a new instance
is to be created.

If an existing instance is found, then the instance is going to be *updated* with the values from the imported row,
otherwise a new row will be created.

In order to test whether the instance already exists, import-export needs to use a field (or a combination of fields)
in the row being imported. The idea is that the field (or fields) will uniquely identify a single instance of the model
type you are importing.

To define which fields identify an instance, use the ``import_id_fields`` meta attribute. You can use this declaration
to indicate which field (or fields) should be used to uniquely identify the row. If you don't declare
``import_id_fields``, then a default declaration is used, in which there is only one field: 'id'.

For example, you can use the 'isbn' number instead of 'id' to uniquely identify a Book as follows::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            import_id_fields = ('isbn',)
            fields = ('isbn', 'name', 'author', 'price',)

.. note::

    If setting ``import_id_fields``, you must ensure that the data can uniquely identify a single row.  If the chosen
    field(s) select more than one row, then a ``MultipleObjectsReturned`` exception will be raised.  If no row is
    identified, then ``DoesNotExist`` exception will be raised.

.. _dynamic_fields:

Using 'dynamic fields' to identify existing instances
-----------------------------------------------------

There are some use-cases where a field defined in ``import_id_fields`` is not present in the dataset.  An example of
this would be dynamic fields, where a field is generated from other data and then used as an identifier.  For example::

    class BookResource(resources.ModelResource):

        def before_import_row(self, row, **kwargs):
            # generate a value for an existing field, based on another field
            row["hash_id"] = hashlib.sha256(row["name"].encode()).hexdigest()

        class Meta:
            model = Book
            # A 'dynamic field' - i.e. is used to identify existing rows
            # but is not present in the dataset
            import_id_fields = ("hash_id",)

In the above example, a dynamic field called *hash_id* is generated and added to the dataset.  In this example, an
error will be raised because *hash_id* is not present in the dataset.  To resolve this, update the dataset before
import to add the dynamic field as a header::

    class BookResource(resources.ModelResource):

        def before_import(self, dataset, **kwargs):
            # mimic a 'dynamic field' - i.e. append field which exists on
            # Book model, but not in dataset
            dataset.headers.append("hash_id")
            super().before_import(dataset, **kwargs)

        def before_import_row(self, row, **kwargs):
            row["hash_id"] = hashlib.sha256(row["name"].encode()).hexdigest()

        class Meta:
            model = Book
            # A 'dynamic field' - i.e. is used to identify existing rows
            # but is not present in the dataset
            import_id_fields = ("hash_id",)


Access instances after import
=============================

Access instance summary data
----------------------------

The instance pk and representation (i.e. output from ``repr()``) can be accessed after import::

    rows = [
        (1, 'Lord of the Rings'),
    ]
    dataset = tablib.Dataset(*rows, headers=['id', 'name'])
    resource = BookResource()
    result = resource.import_data(dataset)

    for row_result in result:
        print("%d: %s" % (row_result.object_id, row_result.object_repr))

Access full instance data
-------------------------

All 'new', 'updated' and 'deleted' instances can be accessed after import if the
:attr:`~import_export.options.ResourceOptions.store_instance` meta attribute is set.

For example, this snippet shows how you can retrieve persisted row data from a result::

    class BookResourceWithStoreInstance(resources.ModelResource):
        class Meta:
            model = Book
            store_instance = True

    rows = [
        (1, 'Lord of the Rings'),
    ]
    dataset = tablib.Dataset(*rows, headers=['id', 'name'])
    resource = BookResourceWithStoreInstance()
    result = resource.import_data(dataset)

    for row_result in result:
        print(row_result.instance.pk)

Handling duplicate data
=======================

If an existing instance is identified during import, then the existing instance will be updated, regardless of whether
the data in the import row is the same as the persisted data or not.  You can configure the import process to skip the
row if it is duplicate by using setting :attr:`~import_export.options.ResourceOptions.skip_unchanged`.

If :attr:`~import_export.options.ResourceOptions.skip_unchanged` is enabled, then the import process will check each
defined import field and compare the imported value with the value on the existing instance, and if all comparisons are
equal, then the row is skipped.  Skipped rows are recorded in the row :class:`~import_export.results.RowResult` object.

The comparison for each field is delegated to the field's widget via
:meth:`~import_export.widgets.Widget.is_equal`.  By default this is a plain equality check, but some widgets override it
where an export / import round-trip cannot preserve the persisted value exactly.
:class:`~import_export.widgets.TimeWidget` and :class:`~import_export.widgets.DateTimeWidget` treat an imported value as
unchanged if it matches either the persisted value or what that value becomes after an export / import round-trip
through the widget's own format, allowing for a small ``rounding_tolerance`` to absorb spreadsheet rounding.  For
example, the default datetime format has no sub-second precision, so re-importing an unmodified export is detected as
unchanged even though the persisted value has microseconds, while a genuine edit of one second or more is still
detected.  :class:`~import_export.widgets.DateWidget` compares dates directly, since they have no sub-second component.
:class:`~import_export.widgets.ManyToManyWidget` compares related objects regardless of order.

The import preview diff uses the same comparison, so values which are equal but render differently (for example a
``DecimalField`` value of ``1803.60`` imported from a spreadsheet cell as ``1803.6``) are not shown as a change.

If you need to change how a single field is compared, override :meth:`~import_export.widgets.Widget.is_equal` on a
custom widget rather than reimplementing :meth:`~.skip_row`.  For example, to treat a text field as unchanged if it
differs only in surrounding whitespace::

    class StrippedCharWidget(widgets.CharWidget):

        def is_equal(self, instance_value, original_value, **kwargs):
            return (instance_value or "").strip() == (original_value or "").strip()


    class BookResource(resources.ModelResource):
        name = fields.Field(attribute="name", column_name="name", widget=StrippedCharWidget())

        class Meta:
            model = Book
            skip_unchanged = True

You can override the :meth:`~.skip_row` method to have full control over the skip row implementation.

Also, the :attr:`~import_export.options.ResourceOptions.report_skipped` option controls whether skipped records appear
in the import :class:`~import_export.results.RowResult` object, and whether skipped records will show in the import
preview page in the Admin UI::

    class BookResource(resources.ModelResource):

        class Meta:
            model = Book
            skip_unchanged = True
            report_skipped = False
            fields = ('id', 'name', 'price',)

.. seealso::

    :doc:`/api_resources`

How to set a value on all imported instances prior to persisting
================================================================

You may have a use-case where you need to set the same value on each instance created during import.
For example, it might be that you need to set a value read at runtime on all instances during import.

You can define your resource to take the associated instance as a param, and then set it on each import instance::

    class BookResource(ModelResource):

        def __init__(self, publisher_id):
            self.publisher_id = publisher_id

        def before_save_instance(self, instance, row, **kwargs):
            instance.publisher_id = self.publisher_id

        class Meta:
            model = Book

See :ref:`dynamically_set_resource_values`.

.. _data_manipulation_on_import:

Data manipulation on import
===========================

Import data often requires transformation or cleaning before it can be properly saved to your Django models.
Import-export provides several hooks to manipulate data during the import process:

* :meth:`~import_export.resources.Resource.before_import` - Called before processing the entire dataset, allowing you
  to modify headers or perform dataset-level transformations.
* :meth:`~import_export.resources.Resource.before_import_row` - Called before processing each individual row, allowing
  you to transform or clean row data.

.. _custom_boolean_handling:

Custom Boolean value handling
-----------------------------

While the ``BooleanWidget`` is set up to accept common variations of
"True" and "False" (and "None"), you may need to handle less common values
or custom boolean representations.

The easiest way to transform custom boolean values is to override the
:meth:`~import_export.resources.Resource.before_import_row` method in your Resource class::

    from import_export import fields, resources, widgets

    class BookResource(resources.ModelResource):
        warn = fields.Field(widget=widgets.BooleanWidget())

        def before_import_row(self, row, **kwargs):
            if "warn" in row.keys():
                # Transform custom values to standard boolean representations
                if row["warn"] in ["warn", "WARN", "warning"]:
                    row["warn"] = True
                elif row["warn"] in ["safe", "SAFE", "ok"]:
                    row["warn"] = False

            return super().before_import_row(row, **kwargs)

        class Meta:
            model = Book

This approach allows you to handle domain-specific boolean values while keeping
the import logic centralized and maintainable.

.. _advanced_data_manipulation_on_export:

Data manipulation on export
===========================
Accessing fields within ``JSONField`` or ``JSONObject``
-------------------------------------------------------
In the same way that it is possible to refer to the relationships of the model by defining a field with double underscore ``__``
syntax, values within ``JSONObject``/ ``JSONField`` can also be accessed but in this case it is necessary to specify it in ``attribute``.
If you will use the resource for import as well, you must mark the field as readonly. If you only want the field for export, marking it as readonly is not necessary::

    from import_export.fields import Field

    class BookResource(resources.ModelResource):
        author_name = Field(attribute="author_json__name", readonly=True)
        author_birthday = Field(attribute="author_json__birthday", readonly=True)

        class Meta:
            model = Book
            fields = ("author_name", "author_birthday",)

In this case, the export looks like this:

    >>> from app.admin import BookResource
    >>> from app.models import Book as B
    >>> queryset = EBook.objects.annotate(
            author_json=JSONObject(
                name=("author__name"),
                birthday=("author__birthday"),
            )
        )
    >>> queryset.first().author_json
    {'name': 'Some Author', 'birthday': '1970-01-01'}
    >>> dataset = BookResource().export(queryset=queryset)
    >>> dataset.csv
    author_name,author_birthday
    Some Author,1970-01-01

.. note::
    Remember that the types that are annotated/stored within these fields are primitive JSON
    data types (strings, numbers, boolean, null) and also composite JSON data types (array and object).
    That is why, in the example, the birthday field within the author_json dictionary is displayed as a string.
    It is recommended that you always declare these fields as readonly even if you only want to use them for export.

Using dehydrate methods
-----------------------
Not all data can be easily extracted from an object/model attribute.
In order to turn complicated data model into a (generally simpler) processed
data structure on export, ``dehydrate_<fieldname>`` method should be defined::

    from import_export.fields import Field

    class BookResource(resources.ModelResource):
        full_title = Field()

        class Meta:
            model = Book

        def dehydrate_full_title(self, book):
            book_name = getattr(book, "name", "unknown")
            author_name = getattr(book.author, "name", "unknown")
            return '%s by %s' % (book_name, author_name)

In this case, the export looks like this:

    >>> from app.admin import BookResource
    >>> dataset = BookResource().export()
    >>> print(dataset.csv)
    full_title,id,name,author,author_email,imported,published,price,categories
    Some book by 1,2,Some book,1,,0,2012-12-05,8.85,1

It is also possible to pass a method name or a callable to the :meth:`~import_export.fields.Field` constructor.
If this method name or callable is supplied, then it will be called as the 'dehydrate' method. For example::

    from import_export.fields import Field

    # Using method name
    class BookResource(resources.ModelResource):
        full_title = Field(dehydrate_method='custom_dehydrate_method')

        class Meta:
            model = Book

        def custom_dehydrate_method(self, book):
            return f"{book.name} by {book.author.name}"

    # Using a callable directly
    def custom_dehydrate_callable(book):
        return f"{book.name} by {book.author.name}"

    class BookResource(resources.ModelResource):
        full_title = Field(dehydrate_method=custom_dehydrate_callable)

        class Meta:
            model = Book


Filtering querysets during export
=================================

You can use :meth:`~import_export.resources.Resource.filter_export` to filter querysets
during export.  See also :ref:`customize_admin_export_forms`.

.. _export_performance:

Export performance
==================

Export does not add ``select_related()`` or ``prefetch_related()`` to the queryset.  A field which reads a related
object therefore runs a query for each exported row:

* a field which uses :class:`~import_export.widgets.ManyToManyWidget` runs one query per row to read the related
  objects.
* a field which loads a foreign key object runs one query per row.  This applies to a declared
  :class:`~import_export.widgets.ForeignKeyWidget` (for example to export the author's name), to
  ``use_natural_foreign_keys``, and to an ``attribute`` which follows a relation (for example ``author__name``).
  A foreign key field which is generated from the model exports the stored id and runs no extra query.

To avoid this, add the relations to the export queryset.  Overriding
:meth:`~import_export.resources.Resource.filter_export` covers both the Admin UI and programmatic exports, because
it receives the queryset in both cases::

    class BookResource(resources.ModelResource):

        def filter_export(self, queryset, **kwargs):
            return queryset.select_related("author").prefetch_related("categories")

        class Meta:
            model = Book

Alternatively, pass a prepared queryset to :meth:`~import_export.resources.Resource.export`, or override
:meth:`~import_export.admin.ExportMixin.get_export_queryset` if only the Admin UI export needs it::

    class BookAdmin(ImportExportModelAdmin):

        def get_export_queryset(self, request):
            return super().get_export_queryset(request).prefetch_related("categories")

Prefetched relations are loaded once for each :attr:`~import_export.options.ResourceOptions.chunk_size` rows, so
exporting 1000 books with the default chunk size of 100 runs 10 queries for ``categories``, not 1000.  A queryset
which uses ``prefetch_related()`` and has no ordering is exported in primary key order.

A :ref:`dehydrate method<advanced_data_manipulation_on_export>` which reads related objects needs the same
treatment.

Modify dataset after export
===========================

The :meth:`~import_export.resources.Resource.after_export` method allows you to modify the
`tablib <https://tablib.readthedocs.io/en/stable/tutorial.html>`_ dataset before it is rendered in the export format.

This can be useful for adding dynamic columns or applying custom logic to the final dataset.

Import and export with different fields
=======================================

If you would like to import one set of fields, and then export a different set, then the recommended way to do this
is to define two resources::

    class BookImportResource(ModelResource):
        class Meta:
            model = Book
            fields = ["id", "name"]


    class BookExportResource(ModelResource):
        class Meta:
            model = Book
            fields = ["id", "name", "published"]

If you are using these resources in the Admin UI, declare them in your
:ref:`admin class<import_export_skip_admin_confirm>`.

Modify xlsx format
==================

It is possible to modify the output of any XLSX export.  The output bytes can be read and then modified using the
`openpyxl <https://openpyxl.readthedocs.io/en/stable/>`_ library (which can be included as an import_export
dependency).

You can override :meth:`~import_export.admin.ExportMixin.get_export_data` as follows::

    def get_export_data(self, file_format, request, queryset, **kwargs):
        blob = super().get_export_data(file_format, request, queryset, **kwargs)
        workbook_data = BytesIO(blob)
        workbook_data.seek(0)
        wb = openpyxl.load_workbook(workbook_data)
        # modify workbook as required
        output = BytesIO()
        wb.save(output)
        return output.getvalue()

Custom export file name
=======================

Customize the export file name by overriding :meth:`~import_export.admin.ExportMixin.get_export_filename`.

Signals
=======

To hook in the import-export workflow, you can connect to ``post_import``,
``post_export`` signals::

    from django.dispatch import receiver
    from import_export.signals import post_import, post_export

    @receiver(post_import, dispatch_uid='balabala...')
    def _post_import(model, **kwargs):
        # model is the actual model instance which after import
        pass

    @receiver(post_export, dispatch_uid='balabala...')
    def _post_export(model, **kwargs):
        # model is the actual model instance which after export
        pass

.. _concurrent-writes:

Concurrent writes
=================

There is specific consideration required if your application allows concurrent writes to data during imports.

For example, consider this scenario:

#. An import process is run to import new books identified by title.
#. The :meth:`~import_export.resources.Resource.get_or_init_instance` is called and identifies that there is no
   existing book with this title, hence the import process will create it as a new record.
#. At that exact moment, another process inserts a book with the same title.
#. As the row import process completes, :meth:`~import_export.resources.Resource.save` is called and an error is thrown
   because the book already exists in the database.

By default, import-export does not prevent this situation from occurring, therefore you need to consider what processes
might be modifying shared tables during imports, and how you can mitigate risks.  If your database enforces integrity,
then you may get errors raised, if not then you may get duplicate data.

Potential solutions are:

* Use one of the :doc:`import workflow<import_workflow>` methods to lock a table during import if the database supports
  it.

  * This should only be done in exceptional cases because there will be a performance impact.
  * You will need to release the lock both in normal workflow and if there are errors.

* Override :meth:`~import_export.resources.Resource.do_instance_save` to perform a
  `update_or_create() <https://docs.djangoproject.com/en/stable/ref/models/querysets/#update_or_create>`_.
  This can ensure that data integrity is maintained if there is concurrent access.

* Modify working practices so that there is no risk of concurrent writes. For example, you could schedule imports to
  only run at night.

This issue may be more prevalent if using :doc:`bulk imports<bulk_import>`.  This is because instances are held in
memory for longer before being written in bulk, therefore there is potentially more risk of another process modifying
an instance before it has been persisted.

Sequence resets
---------------

After an import which created new objects, :meth:`~import_export.resources.ModelResource.after_import` resets the
model's pk sequence, but only if the imported data supplied explicit pk values for created rows.  This supports
fixture-style imports (as in Django's ``loaddata``), where inserting rows with explicit pks can leave the sequence
behind the maximum pk, causing subsequent inserts to fail.

If all created rows had their pk assigned by the database, no reset is performed.  This is because the sequence cannot
be behind in that case, and because the reset itself is not safe under concurrency: on databases such as PostgreSQL it
rewinds the shared sequence to the importing process's view of the maximum pk, which can re-issue pk values already
handed to a concurrent import of the same model, causing duplicate key errors in that import.

If an import mixes rows with and without explicit pk values, the reset still runs, and the above race remains possible
if such imports run concurrently with other writes to the same model.  Avoid supplying pk values in imported data
unless imports are known not to overlap.

Additional configuration
========================

Please refer to the :doc:`API documentation<api_resources>` for additional configuration options.
