from datetime import date, datetime, time
from io import BytesIO
from unittest.mock import patch

import tablib
import xlwt
from core.admin import UUIDBookResource
from core.models import (
    AudioBook,
    Author,
    Book,
    Category,
    EBook,
    NamedAuthor,
    UUIDBook,
)
from core.tests.resources import AuthorResource, BookResource
from django.test import TestCase
from django.utils import translation

from import_export import exceptions, fields, instance_loaders, resources, widgets
from import_export.fields import Field
from import_export.formats import base_formats
from import_export.resources import ModelResource
from import_export.results import RowResult


class AfterImportComparisonTest(TestCase):
    class BookResource(resources.ModelResource):
        is_published = False

        def after_import_row(self, row, row_result, **kwargs):
            if (
                getattr(row_result.original, "published") is None
                and getattr(row_result.instance, "published") is not None
            ):
                self.is_published = True

        class Meta:
            model = Book
            store_instance = True

    def setUp(self):
        super().setUp()
        self.resource = AfterImportComparisonTest.BookResource()
        self.book = Book.objects.create(name="Some book")
        self.dataset = tablib.Dataset(headers=["id", "name", "published"])
        row = [self.book.pk, "Some book", "2023-05-09"]
        self.dataset.append(row)

    def test_after_import_row_check_for_change(self):
        # issue 1583 - assert that `original` object is available to after_import_row()
        self.resource.import_data(self.dataset, raise_errors=True)
        self.assertTrue(self.resource.is_published)


class ImportExportFieldOrderTest(TestCase):
    class BaseBookResource(resources.ModelResource):
        def __init__(self):
            self.field_names = []

        def get_queryset(self):
            return Book.objects.all().order_by("id")

        def import_field(self, field, obj, data, is_m2m=False, **kwargs):
            # mock out import_field() so that we can see the order
            # fields were called
            self.field_names.append(field.column_name)

    class UnorderedBookResource(BaseBookResource):
        class Meta:
            fields = ("price", "id", "name")
            model = Book

    class OrderedBookResource(BaseBookResource):
        class Meta:
            fields = ("price", "id", "name")
            import_order = ["price", "name", "id"]
            export_order = ("price", "name", "id")
            model = Book

    class SubsetOrderedBookResource(BaseBookResource):
        class Meta:
            fields = ("price", "id", "name", "published")
            import_order = ("name",)
            export_order = ("published",)
            model = Book

    class DuplicateFieldsBookResource(BaseBookResource):
        class Meta:
            fields = ("id", "price", "name", "price")
            model = Book

    class FieldsAsListBookResource(BaseBookResource):
        class Meta:
            fields = ["id", "price", "name"]
            model = Book

    class MixedIterableBookResource(BaseBookResource):
        class Meta:
            fields = ("price", "id", "name")
            import_order = ["price", "name", "id"]
            model = Book

    class DeclaredModelFieldBookResource(BaseBookResource):
        # Non-model field, should come after model fields by default
        author_full_name = fields.Field(
            attribute="author",
            column_name="author full name",
        )

        # Order of declared fields in `ModelResource` shouldn't change export order
        categories = fields.Field(
            attribute="categories",
            column_name="categories",
            widget=widgets.ManyToManyWidget(model=Category, field="name"),
        )
        published = fields.Field(
            attribute="published",
            column_name="published",
            widget=widgets.DateWidget("%d.%m.%Y"),
        )
        author = fields.Field(attribute="author__name", column_name="author")

        class Meta:
            model = Book

        def dehydrate_author_full_name(self, obj):
            if obj.author:
                return f"{obj.author.name} Bar"

            return ""

    def setUp(self):
        super().setUp()
        self.pk = Book.objects.create(name="Ulysses", price="1.99").pk
        self.dataset = tablib.Dataset(headers=["id", "name", "price"])
        row = [self.pk, "Some book", "19.99"]
        self.dataset.append(row)

    def test_mixed_iterable(self):
        # 1878
        self.resource = ImportExportFieldOrderTest.MixedIterableBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(["price", "name", "id"], self.resource.field_names)

    def test_defined_import_order(self):
        self.resource = ImportExportFieldOrderTest.OrderedBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(["price", "name", "id"], self.resource.field_names)

    def test_undefined_import_order(self):
        self.resource = ImportExportFieldOrderTest.UnorderedBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(["price", "id", "name"], self.resource.field_names)

    def test_defined_export_order(self):
        self.resource = ImportExportFieldOrderTest.OrderedBookResource()
        data = self.resource.export()
        target = f"price,name,id\r\n1.99,Ulysses,{self.pk}\r\n"
        self.assertEqual(target, data.csv)

    def test_undefined_export_order(self):
        # When export order is not defined,
        # exported order should correspond with 'fields' definition
        self.resource = ImportExportFieldOrderTest.UnorderedBookResource()
        data = self.resource.export()
        target = f"price,id,name\r\n1.99,{self.pk},Ulysses\r\n"
        self.assertEqual(target, data.csv)

    def test_subset_import_order(self):
        self.resource = ImportExportFieldOrderTest.SubsetOrderedBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(
            ["name", "price", "id", "published"], self.resource.field_names
        )

    def test_subset_export_order(self):
        self.resource = ImportExportFieldOrderTest.SubsetOrderedBookResource()
        data = self.resource.export()
        target = f"published,price,id,name\r\n,1.99,{self.pk},Ulysses\r\n"
        self.assertEqual(target, data.csv)

    def test_duplicate_import_order(self):
        self.resource = ImportExportFieldOrderTest.DuplicateFieldsBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(["id", "price", "name"], self.resource.field_names)

    def test_duplicate_export_order(self):
        self.resource = ImportExportFieldOrderTest.DuplicateFieldsBookResource()
        data = self.resource.export()
        target = f"id,price,name\r\n{self.pk},1.99,Ulysses\r\n"
        self.assertEqual(target, data.csv)

    def test_fields_as_list_import_order(self):
        self.resource = ImportExportFieldOrderTest.FieldsAsListBookResource()
        self.resource.import_data(self.dataset)
        self.assertEqual(["id", "price", "name"], self.resource.field_names)

    def test_fields_as_list_export_order(self):
        self.resource = ImportExportFieldOrderTest.FieldsAsListBookResource()
        data = self.resource.export()
        target = f"id,price,name\r\n{self.pk},1.99,Ulysses\r\n"
        self.assertEqual(target, data.csv)

    def test_declared_model_fields_not_alter_export_order(self):
        # Issue (#1663)

        categories = [
            Category.objects.create(name="sci-fi"),
            Category.objects.create(name="romance"),
        ]
        author = Author.objects.create(name="Foo")
        book = Book.objects.create(
            name="The Lord Of The Rings", author=author, published=date(2022, 2, 2)
        )
        book.categories.set(categories)

        self.resource = ImportExportFieldOrderTest.DeclaredModelFieldBookResource()
        declared_field_names = (
            "published",
            "author",  # FK
            "categories",  # M2M
        )
        export_order = self.resource.get_export_order()
        model_fields_names = [
            field.name for field in self.resource._meta.model._meta.get_fields()
        ]

        for declared_field_name in declared_field_names:
            self.assertEqual(
                model_fields_names.index(declared_field_name),
                export_order.index(declared_field_name),
            )

        # Validate non-model field is exported last unless specified
        self.assertEqual(export_order[-1], "author_full_name")

    def test_meta_fields_not_alter_export_order(self):
        class DeclaredModelFieldBookResource(
            ImportExportFieldOrderTest.BaseBookResource
        ):
            # Non-model field, should come after model fields by default
            author_full_name = fields.Field(
                attribute="author",
                column_name="author full name",
            )

            # Order of declared fields in `ModelResource` shouldn't change export order
            categories = fields.Field(
                attribute="categories",
                column_name="categories",
                widget=widgets.ManyToManyWidget(model=Category, field="name"),
            )
            published = fields.Field(
                attribute="published",
                column_name="published",
                widget=widgets.DateWidget("%d.%m.%Y"),
            )
            author = fields.Field(attribute="author__name", column_name="author")

            class Meta:
                model = Book
                fields = (
                    "id",
                    "author__name",
                    "author",
                    "author_full_name",
                    "categories",
                    "published",
                )

            def dehydrate_author_full_name(self, obj):
                if obj.author:
                    return f"{obj.author.name} Bar"

                return ""

        self.resource = DeclaredModelFieldBookResource()
        self.assertEqual(self.resource.get_export_order(), self.resource._meta.fields)

    def test_declared_field_export_order(self):
        # issue 1848
        class DeclaredModelFieldBookResource(
            ImportExportFieldOrderTest.BaseBookResource
        ):
            published = fields.Field(
                attribute="published",
                column_name="date published",
                widget=widgets.DateWidget("%d.%m.%Y"),
            )

            class Meta:
                model = Book
                fields = (
                    "id",
                    "author",
                    "published",
                )
                export_order = (
                    "published",
                    "id",
                    "author",
                )

        self.resource = DeclaredModelFieldBookResource()
        data = self.resource.export()
        target = f"date published,id,author\r\n,{self.pk},\r\n"
        self.assertEqual(target, data.csv)

    def test_export_fields_column_name(self):
        """Test export with declared export_fields and custom column_name"""

        # issue 1846
        class DeclaredModelFieldBookResource(resources.ModelResource):
            published = fields.Field(
                attribute="published",
                column_name="datePublished",
                widget=widgets.DateWidget("%d.%m.%Y"),
            )
            author = fields.Field(column_name="AuthorFooName")

            class Meta:
                model = Book
                fields = (
                    "id",
                    "author",
                    "published",
                )
                export_order = (
                    "published",
                    "id",
                    "author",
                )

            def dehydrate_author(self, obj):
                return obj.author

        self.resource = DeclaredModelFieldBookResource()
        data = self.resource.export()
        target = f"datePublished,id,AuthorFooName\r\n,{self.pk},\r\n"
        self.assertEqual(target, data.csv)


class ImportIdFieldsTestCase(TestCase):
    class BookResource(resources.ModelResource):
        name = fields.Field(attribute="name", column_name="book_name")

        class Meta:
            model = Book
            import_id_fields = ["name"]

    def setUp(self):
        super().setUp()
        self.book = Book.objects.create(name="The Hobbit")
        self.resource = ImportIdFieldsTestCase.BookResource()

    def test_custom_column_name_warns_if_not_present(self):
        dataset = tablib.Dataset(
            *[(self.book.pk, "Some book")], headers=["id", "wrong_name"]
        )
        with self.assertRaises(exceptions.ImportError) as e:
            self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(
            "The following fields are declared in 'import_id_fields' "
            "but are not present in the file headers: book_name",
            str(e.exception),
        )

    def test_custom_column_name_warns_if_not_present_as_error_in_result(self):
        dataset = tablib.Dataset(
            *[(self.book.pk, "Some book")], headers=["id", "wrong_name"]
        )
        res = self.resource.import_data(dataset, raise_errors=False)
        target = (
            "The following fields are declared in 'import_id_fields' "
            "but are not present in the file headers: book_name"
        )
        self.assertEqual(target, str(res.base_errors[0].error))

    def test_missing_headers_message_is_translated_to_spanish(self):
        dataset = tablib.Dataset(
            *[(self.book.pk, "Some book")], headers=["id", "wrong_name"]
        )
        with translation.override("es"):
            res = self.resource.import_data(dataset, raise_errors=False)
        self.assertEqual(
            "Los siguientes campos están declarados en 'import_id_fields' pero "
            "no están presentes en los encabezados del archivo: book_name",
            str(res.base_errors[0].error),
        )

    def test_missing_import_id_field_raises_exception(self):
        class TestBookResource(resources.ModelResource):
            class Meta:
                model = Book
                import_id_fields = ("id", "a", "b")

        resource = TestBookResource()

        book = Book.objects.create(name="Some book")
        row = [book.pk, "Some book"]
        dataset = tablib.Dataset(*[row], headers=["id", "name"])
        dataset.append(row)

        with self.assertRaises(exceptions.ImportError) as e:
            resource.import_data(dataset, raise_errors=True)
        self.assertEqual(
            "The following fields are declared in 'import_id_fields' "
            "but are not present in the resource fields: a, b",
            str(e.exception),
        )

    def test_missing_resource_fields_message_is_translated_to_spanish(self):
        class TestBookResource(resources.ModelResource):
            class Meta:
                model = Book
                import_id_fields = ("id", "a", "b")

        dataset = tablib.Dataset(*[(self.book.pk, "Some book")], headers=["id", "name"])
        with translation.override("es"):
            res = TestBookResource().import_data(dataset, raise_errors=False)
        self.assertEqual(
            "Los siguientes campos están declarados en 'import_id_fields' pero "
            "no están presentes en los campos del recurso: a, b",
            str(res.base_errors[0].error),
        )

    def test_multiple_import_id_fields(self):
        class BookResource(resources.ModelResource):
            class Meta:
                model = Book
                import_id_fields = ("id", "name", "author_email")

        self.resource = BookResource()
        dataset = tablib.Dataset(
            *[(self.book.pk, "Goldeneye", "ian.fleming@example.com")],
            headers=["A", "name", "B"],
        )
        with self.assertRaises(exceptions.ImportError) as e:
            self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(
            "The following fields are declared in 'import_id_fields' "
            "but are not present in the file headers: id, author_email",
            str(e.exception),
        )

    def test_dynamic_import_id_fields(self):
        # issue 1834
        class BookResource(resources.ModelResource):
            def before_import(self, dataset, **kwargs):
                # mimic a 'dynamic field' - i.e. append field which exists on
                # Book model, but not in dataset
                dataset.headers.append("price")
                super().before_import(dataset, **kwargs)

            class Meta:
                model = Book
                import_id_fields = ("price",)

        self.resource = BookResource()
        dataset = tablib.Dataset(
            *[("Goldeneye", "ian.fleming@example.com")],
            headers=["name", "author_email"],
        )
        result = self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(1, result.totals["new"])
        self.assertEqual("Goldeneye", Book.objects.latest("id").name)


class ForceInsertOnCreateTestCase(TestCase):
    """
    A row classified as "new" must never update an existing database row, even
    if the import supplies a pk which already exists but which is not visible
    to the instance loader.
    """

    def setUp(self):
        super().setUp()
        self.allowed = Book.objects.create(
            name="allowed", author_email="allowed@example.com"
        )
        self.forbidden = Book.objects.create(
            name="forbidden", author_email="forbidden@example.com"
        )

        allowed_pk = self.allowed.pk

        class ScopedBookResource(resources.ModelResource):
            def get_queryset(self):
                return Book.objects.filter(pk=allowed_pk)

            class Meta:
                model = Book

        self.resource = ScopedBookResource()
        self.dataset = tablib.Dataset(headers=["id", "name"])
        self.dataset.append([self.forbidden.pk, "overwritten"])

    def _assert_forbidden_unchanged(self):
        self.forbidden.refresh_from_db()
        self.assertEqual("forbidden", self.forbidden.name)
        self.assertEqual("forbidden@example.com", self.forbidden.author_email)
        self.assertEqual(2, Book.objects.count())

    def test_scoped_queryset_does_not_overwrite_existing_pk(self):
        result = self.resource.import_data(self.dataset)

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertEqual(0, result.totals["new"])
        self.assertEqual(0, result.totals["update"])
        self._assert_forbidden_unchanged()

    def test_scoped_queryset_does_not_overwrite_existing_pk_raise_errors(self):
        with self.assertRaises(exceptions.ImportError):
            self.resource.import_data(self.dataset, raise_errors=True)
        self._assert_forbidden_unchanged()

    def test_scoped_queryset_dry_run_reports_error_not_new(self):
        # the preview must not report the row as "new"
        result = self.resource.import_data(self.dataset, dry_run=True)

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertEqual(0, result.totals["new"])
        self._assert_forbidden_unchanged()

    def test_import_id_fields_miss_does_not_overwrite_existing_pk(self):
        # the lookup is on 'name' which does not match, so the row is "new",
        # but the row also carries the pk of an existing instance
        class BookResource(resources.ModelResource):
            class Meta:
                model = Book
                import_id_fields = ("name",)

        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append([self.forbidden.pk, "no such book"])
        result = BookResource().import_data(dataset)

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self._assert_forbidden_unchanged()

    def test_create_with_unused_pk_succeeds(self):
        # a new pk which does not exist is still inserted
        new_pk = Book.objects.latest("id").pk + 100
        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append([new_pk, "brand new"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["new"])
        self.assertEqual("brand new", Book.objects.get(pk=new_pk).name)

    def test_update_of_visible_instance_succeeds(self):
        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append([self.allowed.pk, "updated"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("updated", self.allowed.name)


class ForceInsertOnCreateInheritedModelTestCase(TestCase):
    """
    With multi-table inheritance, a row classified as "new" must not update an
    existing row of the parent model, even if the import supplies the pk of a
    parent row which has no corresponding child row.
    """

    def setUp(self):
        super().setUp()
        self.allowed = AudioBook.objects.create(
            name="allowed", author_email="allowed@example.com", narrator="me"
        )
        self.forbidden = AudioBook.objects.create(
            name="forbidden", author_email="forbidden@example.com", narrator="them"
        )
        # a parent row which has no child row
        self.book = Book.objects.create(name="book", author_email="book@example.com")
        allowed_pk = self.allowed.pk

        class ScopedAudioBookResource(resources.ModelResource):
            def get_queryset(self):
                return AudioBook.objects.filter(pk=allowed_pk)

            class Meta:
                model = AudioBook
                fields = ("id", "book_ptr", "name", "narrator")

        self.resource = ScopedAudioBookResource()

    def _assert_rejected(self, dataset, **kwargs):
        result = self.resource.import_data(dataset, **kwargs)

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertEqual(0, result.totals["new"])
        self.assertEqual(0, result.totals["update"])
        self.book.refresh_from_db()
        self.assertEqual("book", self.book.name)
        self.assertEqual("book@example.com", self.book.author_email)
        self.forbidden.refresh_from_db()
        self.assertEqual("forbidden", self.forbidden.name)
        self.assertEqual("forbidden@example.com", self.forbidden.author_email)
        self.assertEqual("them", self.forbidden.narrator)
        self.assertEqual(3, Book.objects.count())
        self.assertEqual(2, AudioBook.objects.count())

    def test_create_does_not_overwrite_parent_only_row(self):
        dataset = tablib.Dataset(headers=["id", "name", "narrator"])
        dataset.append([self.book.pk, "overwritten", "x"])
        self._assert_rejected(dataset)

    def test_create_does_not_overwrite_parent_only_row_dry_run(self):
        # the preview must not report the row as "new"
        dataset = tablib.Dataset(headers=["id", "name", "narrator"])
        dataset.append([self.book.pk, "overwritten", "x"])
        self._assert_rejected(dataset, dry_run=True)

    def test_create_does_not_overwrite_parent_only_row_using_parent_link(self):
        # the parent pk is not supplied directly, but via the link to the parent
        dataset = tablib.Dataset(headers=["book_ptr", "name", "narrator"])
        dataset.append([self.book.pk, "overwritten", "x"])
        self._assert_rejected(dataset)

    def test_create_does_not_overwrite_existing_child_row(self):
        dataset = tablib.Dataset(headers=["id", "name", "narrator"])
        dataset.append([self.forbidden.pk, "overwritten", "x"])
        self._assert_rejected(dataset)

    def test_create_does_not_overwrite_existing_child_row_using_parent_link(self):
        dataset = tablib.Dataset(headers=["book_ptr", "name", "narrator"])
        dataset.append([self.forbidden.pk, "overwritten", "x"])
        self._assert_rejected(dataset)

    def test_create_without_pk_succeeds(self):
        dataset = tablib.Dataset(headers=["name", "narrator"])
        dataset.append(["brand new", "x"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["new"])
        self.assertEqual("x", AudioBook.objects.get(name="brand new").narrator)
        self.assertEqual(4, Book.objects.count())
        self.assertEqual(3, AudioBook.objects.count())

    def test_create_with_unused_pk_succeeds(self):
        new_pk = Book.objects.latest("id").pk + 100
        dataset = tablib.Dataset(headers=["id", "name", "narrator"])
        dataset.append([new_pk, "brand new", "x"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["new"])
        self.assertEqual("brand new", AudioBook.objects.get(pk=new_pk).name)
        self.assertEqual("brand new", Book.objects.get(pk=new_pk).name)


class PrimaryKeyUnchangedOnUpdateTestCase(TestCase):
    """
    A row classified as an "update" must only ever update the instance returned
    by the instance loader.  If ``import_id_fields`` identifies the row by a field
    other than the pk, the import must not be able to change the pk of the loaded
    instance, because the save would then be applied to a different database row.
    """

    def setUp(self):
        super().setUp()
        self.allowed = Book.objects.create(
            name="allowed", author_email="allowed@example.com", price=1
        )
        self.forbidden = Book.objects.create(
            name="forbidden", author_email="forbidden@example.com", price=2
        )
        self.resource = self._get_resource()
        self.dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        self.dataset.append([self.forbidden.pk, "allowed", "changed@example.com"])

    def _get_resource(self, **meta_options):
        allowed_pk = self.allowed.pk

        class ScopedBookResource(resources.ModelResource):
            def get_queryset(self):
                return Book.objects.filter(pk=allowed_pk)

            class Meta:
                model = Book
                fields = ("id", "name", "author_email")
                import_id_fields = ("name",)

        for name, value in meta_options.items():
            setattr(ScopedBookResource._meta, name, value)
        return ScopedBookResource()

    def _assert_unchanged(self):
        self.allowed.refresh_from_db()
        self.assertEqual("allowed", self.allowed.name)
        self.assertEqual("allowed@example.com", self.allowed.author_email)
        self.forbidden.refresh_from_db()
        self.assertEqual("forbidden", self.forbidden.name)
        self.assertEqual("forbidden@example.com", self.forbidden.author_email)
        self.assertEqual(2, self.forbidden.price)
        self.assertEqual(2, Book.objects.count())

    def _assert_row_error(self, result):
        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertEqual(0, result.totals["new"])
        self.assertEqual(0, result.totals["update"])
        self.assertIn(
            "primary key of an existing instance cannot be changed",
            str(result.rows[0].errors[0].error),
        )

    def test_update_does_not_overwrite_other_pk(self):
        result = self.resource.import_data(self.dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_raise_errors(self):
        with self.assertRaises(exceptions.ImportError):
            self.resource.import_data(self.dataset, raise_errors=True)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_dry_run(self):
        # the preview must not report the row as an "update"
        result = self.resource.import_data(self.dataset, dry_run=True)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_clean_model_instances(self):
        resource = self._get_resource(clean_model_instances=True)
        result = resource.import_data(self.dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_skip_diff(self):
        resource = self._get_resource(skip_diff=True)
        result = resource.import_data(self.dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_skip_unchanged(self):
        resource = self._get_resource(skip_unchanged=True)
        result = resource.import_data(self.dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_use_bulk(self):
        resource = self._get_resource(use_bulk=True)
        result = resource.import_data(self.dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_does_not_insert_copy_with_unused_pk(self):
        # a pk which does not exist must not result in the loaded instance
        # being inserted as a copy and reported as an "update"
        unused_pk = Book.objects.latest("id").pk + 100
        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append([unused_pk, "allowed", "changed@example.com"])
        result = self.resource.import_data(dataset)

        self._assert_row_error(result)
        self._assert_unchanged()

    def test_update_with_matching_pk_succeeds(self):
        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append([self.allowed.pk, "allowed", "changed@example.com"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("changed@example.com", self.allowed.author_email)
        self.forbidden.refresh_from_db()
        self.assertEqual("forbidden@example.com", self.forbidden.author_email)

    def test_update_with_blank_pk_succeeds(self):
        # a pk column which is present but empty is treated as not supplied
        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append(["", "allowed", "changed@example.com"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("changed@example.com", self.allowed.author_email)
        self.assertEqual(2, Book.objects.count())

    def test_update_with_pk_of_different_type_succeeds(self):
        # the pk is declared without a widget, so the imported value is a str
        # which has to be compared with the int pk of the loaded instance
        allowed_pk = self.allowed.pk

        class NoWidgetBookResource(resources.ModelResource):
            id = fields.Field(attribute="id", column_name="id")

            def get_queryset(self):
                return Book.objects.filter(pk=allowed_pk)

            class Meta:
                model = Book
                fields = ("id", "name", "author_email")
                import_id_fields = ("name",)

        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append([str(self.allowed.pk), "allowed", "changed@example.com"])
        result = NoWidgetBookResource().import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("changed@example.com", self.allowed.author_email)

        # a different pk is still rejected
        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append([str(self.forbidden.pk), "allowed", "again@example.com"])
        result = NoWidgetBookResource().import_data(dataset)
        self._assert_row_error(result)
        self.forbidden.refresh_from_db()
        self.assertEqual("forbidden@example.com", self.forbidden.author_email)

    def test_update_with_uuid_pk_succeeds(self):
        # the default widget for a UUIDField returns a str
        book = UUIDBook.objects.create(name="uuid book")
        dataset = tablib.Dataset(headers=["id", "name"])
        dataset.append([str(book.pk), "updated"])
        result = UUIDBookResource().import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        book.refresh_from_db()
        self.assertEqual("updated", book.name)
        self.assertEqual(1, UUIDBook.objects.count())

    def test_update_with_unconvertible_pk_is_rejected(self):
        # the pk is declared without a widget, so the imported value is a str
        # which the model field cannot convert in order to compare it with the
        # pk of the loaded instance: this must be treated as a changed pk
        allowed_pk = self.allowed.pk

        class NoWidgetBookResource(resources.ModelResource):
            id = fields.Field(attribute="id", column_name="id")

            def get_queryset(self):
                return Book.objects.filter(pk=allowed_pk)

            class Meta:
                model = Book
                fields = ("id", "name", "author_email")
                import_id_fields = ("name",)

        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append(["abc", "allowed", "changed@example.com"])
        result = NoWidgetBookResource().import_data(dataset)

        self._assert_row_error(result)
        self.assertIn("imported: 'abc'", str(result.rows[0].errors[0].error))
        self._assert_unchanged()

    def test_update_does_not_overwrite_other_pk_cached_instance_loader(self):
        # CachedInstanceLoader returns the same instance for each row with the
        # same identifier, so a rejected pk must not remain on that instance
        resource = self._get_resource(
            instance_loader_class=instance_loaders.CachedInstanceLoader
        )
        row = [self.forbidden.pk, "allowed", "changed@example.com"]
        dataset = tablib.Dataset(headers=["id", "name", "author_email"])
        dataset.append(row)
        dataset.append(row)
        result = resource.import_data(dataset, use_transactions=False)

        self.assertTrue(result.has_errors())
        self.assertEqual(2, result.totals["error"])
        self.assertEqual(0, result.totals["update"])
        self._assert_unchanged()

    def test_update_without_pk_column_succeeds(self):
        dataset = tablib.Dataset(headers=["name", "author_email"])
        dataset.append(["allowed", "changed@example.com"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("changed@example.com", self.allowed.author_email)


class PrimaryKeyUnchangedOnUpdateInheritedModelTestCase(TestCase):
    """
    With multi-table inheritance, the pk of the parent model (``id``) is a
    separate attribute to the pk of the child model (``book_ptr``).  Changing
    either during an update would cause a different row to be written.
    """

    def setUp(self):
        super().setUp()
        self.allowed = AudioBook.objects.create(
            name="allowed", author_email="allowed@example.com", narrator="me"
        )
        self.forbidden = AudioBook.objects.create(
            name="forbidden", author_email="forbidden@example.com", narrator="them"
        )
        allowed_pk = self.allowed.pk

        class ScopedAudioBookResource(resources.ModelResource):
            def get_queryset(self):
                return AudioBook.objects.filter(pk=allowed_pk)

            class Meta:
                model = AudioBook
                fields = ("id", "book_ptr", "name", "narrator")
                import_id_fields = ("name",)

        self.resource = ScopedAudioBookResource()

    def _assert_rejected(self, dataset):
        result = self.resource.import_data(dataset)

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertIn(
            "primary key of an existing instance cannot be changed",
            str(result.rows[0].errors[0].error),
        )
        for instance, values in (
            (self.allowed, ("allowed", "allowed@example.com", "me")),
            (self.forbidden, ("forbidden", "forbidden@example.com", "them")),
        ):
            instance.refresh_from_db()
            self.assertEqual(
                values, (instance.name, instance.author_email, instance.narrator)
            )
        self.assertEqual(2, Book.objects.count())
        self.assertEqual(2, AudioBook.objects.count())

    def test_update_does_not_overwrite_other_parent_pk(self):
        dataset = tablib.Dataset(headers=["id", "name", "narrator"])
        dataset.append([self.forbidden.pk, "allowed", "changed"])
        self._assert_rejected(dataset)

    def test_update_does_not_overwrite_other_child_pk(self):
        dataset = tablib.Dataset(headers=["book_ptr", "name", "narrator"])
        dataset.append([self.forbidden.pk, "allowed", "changed"])
        self._assert_rejected(dataset)

    def test_update_with_matching_pks_succeeds(self):
        dataset = tablib.Dataset(headers=["id", "book_ptr", "name", "narrator"])
        dataset.append([self.allowed.pk, self.allowed.pk, "allowed", "changed"])
        result = self.resource.import_data(dataset, raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.allowed.refresh_from_db()
        self.assertEqual("changed", self.allowed.narrator)
        self.forbidden.refresh_from_db()
        self.assertEqual("them", self.forbidden.narrator)


class PrimaryKeyNonModelInstanceTestCase(TestCase):
    """
    A resource which is not a ``ModelResource`` can import instances which are
    not Django models.  The pk of such an instance is read from its ``pk``
    attribute (if any), and there are no parent models to take into account.
    """

    class Instance:
        def __init__(self, pk=None, name=None):
            self.pk = pk
            self.name = name
            self.save_kwargs = None

        def save(self, **kwargs):
            self.save_kwargs = kwargs

    def setUp(self):
        super().setUp()
        self.instance = self.Instance(pk=1, name="existing")
        self.saved = []

    def _get_resource(self, new):
        test = self

        class NonModelResource(resources.Resource):
            pk = fields.Field(attribute="pk", column_name="pk")
            name = fields.Field(attribute="name", column_name="name")

            class Meta:
                import_id_fields = ("name",)
                instance_loader_class = instance_loaders.BaseInstanceLoader

            def get_or_init_instance(self, instance_loader, row):
                if new:
                    return test.Instance(), True
                return test.instance, False

            def do_instance_save(self, instance, is_create):
                super().do_instance_save(instance, is_create)
                test.saved.append(instance)

        return NonModelResource()

    def _import(self, new, row, **kwargs):
        dataset = tablib.Dataset(headers=["pk", "name"])
        dataset.append(row)
        return self._get_resource(new).import_data(dataset, **kwargs)

    def test_create_forces_insert(self):
        result = self._import(True, [2, "created"], raise_errors=True)

        self.assertEqual(1, result.totals["new"])
        self.assertEqual(1, len(self.saved))
        self.assertEqual(2, self.saved[0].pk)
        self.assertEqual({"force_insert": True}, self.saved[0].save_kwargs)

    def test_update_with_matching_pk_succeeds(self):
        result = self._import(False, [1, "updated"], raise_errors=True)

        self.assertEqual(1, result.totals["update"])
        self.assertEqual([self.instance], self.saved)
        self.assertEqual("updated", self.instance.name)
        self.assertEqual({"force_insert": False}, self.instance.save_kwargs)

    def test_update_with_changed_pk_is_rejected(self):
        result = self._import(False, [2, "updated"])

        self.assertTrue(result.has_errors())
        self.assertEqual(RowResult.IMPORT_TYPE_ERROR, result.rows[0].import_type)
        self.assertEqual(0, result.totals["update"])
        self.assertIn(
            "primary key of an existing instance cannot be changed by an import "
            "(existing: '1', imported: '2')",
            str(result.rows[0].errors[0].error),
        )
        self.assertEqual([], self.saved)
        self.assertEqual(1, self.instance.pk)

    def test_update_with_changed_pk_is_rejected_for_reused_instance(self):
        # the same instance is returned for each row, so a rejected pk must not
        # remain on the instance, or it would be accepted for the next row
        dataset = tablib.Dataset(headers=["pk", "name"])
        dataset.append([2, "updated"])
        dataset.append([2, "updated"])
        result = self._get_resource(False).import_data(dataset)

        self.assertEqual(2, result.totals["error"])
        self.assertEqual(0, result.totals["update"])
        self.assertEqual([], self.saved)
        self.assertEqual(1, self.instance.pk)


class ImportWithMissingFields(TestCase):
    # issue 1517
    @patch("import_export.resources.logger")
    @patch("import_export.fields.Field.save")
    def test_import_with_missing_field_in_row(self, mock_field_save, mock_logger):
        dataset = tablib.Dataset(*[(1, "Some book")], headers=["id", "name"])
        self.resource = BookResource()
        result = self.resource.import_data(dataset)
        self.assertFalse(result.has_errors())
        mock_logger.debug.assert_any_call(
            "skipping field '<import_export.fields.Field: author_email>' "
            "- column name 'author_email' is not present in row"
        )
        self.assertEqual(2, mock_field_save.call_count)

    def test_import_row_with_no_defined_id_field(self):
        """Ensure a row with no id field can be imported (issue 1812)."""
        self.assertEqual(0, Author.objects.count())
        dataset = tablib.Dataset(*[("J. R. R. Tolkien",)], headers=["name"])
        self.resource = AuthorResource()
        self.resource.import_data(dataset)
        self.assertEqual(1, Author.objects.count())


class CustomColumnNameImportTest(TestCase):
    """
    If a custom field is declared, import should work if either the Field's
    attribute name or column name is referenced in the ``fields`` list (issue 1815).
    """

    fixtures = ["author"]

    class _EBookResource(ModelResource):
        published = Field(attribute="published", column_name="published_date")

        class Meta:
            model = EBook
            fields = ("id", "name", "published_date")

    def setUp(self):
        super().setUp()
        self.resource = CustomColumnNameImportTest._EBookResource()

    def test_import_with_column_alias_in_fields_list(self):
        self.assertEqual(0, EBook.objects.count())
        dataset = tablib.Dataset(
            *[(1, "Moonraker", "1955-04-05")], headers=["id", "name", "published_date"]
        )
        self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(1, EBook.objects.count())
        self.assertEqual(date(1955, 4, 5), EBook.objects.first().published)


class CustomPrimaryKeyRelationImportTest(TestCase):
    """
    Test issue 1852.
    Ensure import works when a relation has a custom primary key.
    """

    def setUp(self):
        super().setUp()
        # The name for this object is the PK
        self.named_author = NamedAuthor.objects.create(name="Ian Fleming")
        self.resource = UUIDBookResource()

    def test_custom_column_name_warns_if_not_present(self):
        dataset = tablib.Dataset(
            *[("Moonraker", "Ian Fleming")], headers=["name", "author"]
        )
        self.assertEqual(0, UUIDBook.objects.count())
        self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(1, UUIDBook.objects.count())


class DeclaredFieldWithNoAttributeTestCase(TestCase):
    """
    If a custom field is declared, import should skip setting an attribute if the
    Field declaration has no attribute name.
    # 1874
    """

    class _EBookResource(ModelResource):
        published = Field(column_name="published")

        class Meta:
            model = EBook
            fields = ("id", "name", "published")

    def setUp(self):
        super().setUp()
        self.resource = DeclaredFieldWithNoAttributeTestCase._EBookResource()

    @patch("import_export.resources.logger")
    def test_import_with_no_attribute(self, mock_logger):
        self.assertEqual(0, EBook.objects.count())
        dataset = tablib.Dataset(
            *[(1, "Moonraker", "1955-04-05")], headers=["id", "name", "published"]
        )
        self.resource.import_data(dataset, raise_errors=True)
        self.assertEqual(1, EBook.objects.count())
        self.assertIsNone(EBook.objects.first().published)
        mock_logger.debug.assert_any_call(
            "skipping field '<import_export.fields.Field: published>' "
            "- field attribute is not defined"
        )


class QuerysetValuesOnExportTest(TestCase):
    """
    Issue 2020 - export should handle QuerySet.values()
    """

    class _EBookResource(ModelResource):

        def get_queryset(self):
            return EBook.objects.all().values("id", "name", "published")

        class Meta:
            model = EBook
            fields = ("id", "name", "published")

    def setUp(self):
        super().setUp()
        self.resource = QuerysetValuesOnExportTest._EBookResource()
        EBook.objects.create(id=101, name="Moonraker", published=date(1955, 4, 5))

    def test_export(self):
        res = self.resource.export()
        self.assertEqual(1, len(res.dict))
        self.assertDictEqual(
            {"id": "101", "name": "Moonraker", "published": "1955-04-05"},
            res.dict.pop(),
        )

    def test_get_value_returns_none_when_attribute_missing(self):
        instance = {"some_other_key": "value"}
        field = Field(attribute="missing_attribute")

        result = field.get_value(instance)
        self.assertIsNone(result)


class XLSImportTest(TestCase):
    """
    Import from an xls file, where dates, times and errors are stored as numbers.
    See #152 and #323.
    """

    def setUp(self):
        self.resource = resources.modelresource_factory(Book)()
        self.format = base_formats.XLS()

    def test_import_own_export(self):
        values = {
            "published": date(2024, 5, 17),
            "published_time": time(13, 45, 10),
            "added": datetime(2024, 5, 17, 8, 30, 15),
        }
        book = Book.objects.create(name="Some book", **values)
        dataset = self.resource.export(force_native_type=True)
        xls_data = self.format.export_data(dataset)
        Book.objects.update(published=None, published_time=None, added=None)

        self.resource.import_data(
            self.format.create_dataset(xls_data),
            raise_errors=True,
        )
        book.refresh_from_db()
        self.assertEqual(values, {name: getattr(book, name) for name in values})

    def test_import_error_cell_is_not_saved_as_number(self):
        wb = xlwt.Workbook()
        ws = wb.add_sheet("Sheet1")
        for col, header in enumerate(("id", "name", "price")):
            ws.write(0, col, header)
        ws.write(1, 0, 1)
        ws.write(1, 1, "Some book")
        ws.row(1).set_cell_error(2, 42)  # #N/A
        xls_data = BytesIO()
        wb.save(xls_data)

        result = self.resource.import_data(
            self.format.create_dataset(xls_data.getvalue())
        )
        self.assertTrue(result.has_errors() or result.has_validation_errors())
        self.assertFalse(Book.objects.filter(price=42).exists())
