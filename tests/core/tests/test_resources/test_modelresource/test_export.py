from datetime import date
from unittest import mock

import tablib
from core.admin import BookResource
from core.models import Author, Book, Category, EBook
from django.db import connection
from django.db.models import CharField, Prefetch, QuerySet, Value
from django.db.models.functions import Cast, JSONObject, TruncDate
from django.test import TestCase

from import_export import widgets
from import_export.fields import Field
from import_export.resources import ModelResource, Resource, _is_many_to_many_path


class ExportFunctionalityTest(TestCase):
    fixtures = ["author"]

    def setUp(self):
        self.resource = BookResource()
        self.book = Book.objects.create(name="Some book")
        self.dataset = tablib.Dataset(headers=["id", "name", "author_email", "price"])
        row = [self.book.pk, "Some book", "test@example.com", "10.25"]
        self.dataset.append(row)

    def test_get_export_headers(self):
        headers = self.resource.get_export_headers()
        self.assertEqual(
            headers,
            [
                "id",
                "name",
                "author",
                "author_email",
                "imported",
                "published",
                "published_time",
                "price",
                "added",
                "categories",
            ],
        )

    def test_export(self):
        with self.assertNumQueries(2):
            dataset = self.resource.export(queryset=Book.objects.all())
            self.assertEqual(len(dataset), 1)

    def test_export_with_foreign_keys(self):
        """
        Test that export() containing foreign keys doesn't generate
        extra query for every row.
        Fixes #974
        """
        author = Author.objects.create()
        self.book.author = author
        self.book.save()
        Book.objects.create(name="Second book", author=Author.objects.create())
        Book.objects.create(name="Third book", author=Author.objects.create())

        with self.assertNumQueries(2):
            dataset = self.resource.export(Book.objects.prefetch_related("categories"))
            self.assertEqual(dataset.dict[0]["author"], author.pk)
            self.assertEqual(len(dataset), 3)

    def test_export_iterable(self):
        with self.assertNumQueries(2):
            dataset = self.resource.export(queryset=list(Book.objects.all()))
            self.assertEqual(len(dataset), 1)

    def test_export_prefetch_related(self):
        with self.assertNumQueries(2):
            dataset = self.resource.export(
                queryset=Book.objects.prefetch_related("categories").all()
            )
            self.assertEqual(len(dataset), 1)

    def test_export_prefetches_many_to_many_fields(self):
        fiction = Category.objects.create(name="Fiction")
        poetry = Category.objects.create(name="Poetry")
        self.book.categories.set([fiction, poetry])
        for i in range(5):
            Book.objects.create(name=f"Book {i}").categories.set([poetry])

        with self.assertNumQueries(2):
            dataset = self.resource.export(queryset=Book.objects.order_by("pk"))

        self.assertEqual(len(dataset), 6)
        self.assertEqual(dataset.dict[0]["categories"], f"{fiction.pk},{poetry.pk}")
        self.assertEqual(dataset.dict[1]["categories"], str(poetry.pk))

    def test_export_keeps_existing_prefetch(self):
        self.book.categories.add(Category.objects.create(name="Fiction"))
        queryset = Book.objects.prefetch_related(
            Prefetch("categories", queryset=Category.objects.none())
        )
        with self.assertNumQueries(1):
            dataset = self.resource.export(queryset=queryset)
        self.assertEqual(dataset.dict[0]["categories"], "")

    def test_export_does_not_prefetch_unselected_many_to_many(self):
        queryset = Book.objects.all()
        with mock.patch.object(QuerySet, "prefetch_related") as prefetch:
            self.resource.export(queryset=queryset, export_fields=["id", "name"])
        prefetch.assert_not_called()

    def test_export_does_not_prefetch_dehydrated_many_to_many(self):
        class _BookResource(BookResource):
            def dehydrate_categories(self, book):
                return "-"

        Book.objects.create(name="Another book")
        with self.assertNumQueries(1):
            dataset = _BookResource().export(queryset=Book.objects.all())
        self.assertEqual(dataset.dict[0]["categories"], "-")

    def test_export_values_queryset_is_not_prefetched(self):
        with self.assertNumQueries(1):
            dataset = self.resource.export(queryset=Book.objects.values())
        self.assertEqual(dataset.dict[0]["name"], "Some book")
        self.assertEqual(dataset.dict[0]["categories"], "")

    def test_export_combined_queryset_is_not_prefetched(self):
        Book.objects.create(name="Another book")
        queryset = Book.objects.filter(name="Some book").union(
            Book.objects.filter(name="Another book")
        )
        dataset = self.resource.export(queryset=queryset)
        self.assertEqual(len(dataset), 2)

    def test_export_skips_prefetch_for_chunks_above_query_param_limit(self):
        class _BookResource(BookResource):
            class Meta:
                chunk_size = 10

        Book.objects.create(name="Another book")
        with (
            mock.patch.object(
                type(connection.features),
                "max_query_params",
                new_callable=mock.PropertyMock,
                return_value=5,
            ),
            self.assertNumQueries(3),
        ):
            _BookResource().export(queryset=Book.objects.order_by("pk"))

    def test_export_reverse_many_to_many_query_name_is_not_prefetched(self):
        class CategoryResource(ModelResource):
            book = Field(attribute="book", widget=widgets.ManyToManyWidget(Book))

            class Meta:
                model = Category
                fields = ("id", "book")

        self.book.categories.add(Category.objects.create(name="Fiction"))
        dataset = CategoryResource().export(queryset=Category.objects.all())
        self.assertEqual(dataset.dict[0]["book"], "")

    def test_export_handles_named_queryset_parameter(self):
        class _BookResource(BookResource):
            def before_export(self, queryset, **kwargs):
                self.qs = queryset
                self.kwargs_ = kwargs

        self.resource = _BookResource()
        # when queryset is supplied, it should be passed to before_export()
        self.resource.export(queryset=Book.objects.all(), **{"a": 1})
        self.assertEqual(Book.objects.count(), len(self.resource.qs))
        self.assertEqual({"a": 1}, self.resource.kwargs_)

    def test_export_declared_field(self):
        # test that declared fields with no attribute return empty value
        # see 1874
        class EBookResource(ModelResource):
            published = Field(column_name="published")

            class Meta:
                model = EBook
                fields = ("id", "published")

        resource = EBookResource()

        self.book.published = date(1955, 4, 5)
        self.book.save()
        dataset = resource.export()
        self.assertEqual("", dataset.dict[0]["published"])

    def test_export_declared_field_custom_name(self):
        # test that declared fields with a name which differs from attribute and
        # column_name is exported
        # see 1893
        class EBookResource(ModelResource):
            auteur_name = Field(attribute="author__name", column_name="Author Name")

            class Meta:
                model = EBook
                fields = ("id", "auteur_name")

        resource = EBookResource()

        self.book.author = Author.objects.get(pk=5)
        self.book.save()
        dataset = resource.export()
        self.assertEqual("Ian Fleming", dataset.dict[0]["Author Name"])

    def test_export_declared_field_value_and_dict_key(self):
        # Test when attribute value is a dict and
        # you want to access to return an specific key value

        class EBookResource(ModelResource):
            author_name = Field(
                attribute="author_json__name", column_name="Author Name"
            )
            author_birthdate = Field(
                attribute="author_json__birthdate", column_name="Author Birthdate"
            )
            custom_attribute = Field(
                attribute="author_json__none_attribute_value__non_existentattribute",
                column_name="Custom Attribute",
            )

            class Meta:
                model = EBook
                fields = ("id", "author_name", "author_birthdate", "custom_attribute")

        self.book.author = Author.objects.get(pk=5)
        self.book.save()
        resource = EBookResource()
        author_json_value = {
            "name": "Ian Fleming",
            "birthdate": "1908-05-28",
            "none_attribute_value": None,
        }
        queryset = EBook.objects.annotate(
            author_json=JSONObject(
                name=("author__name"),
                birthdate=Cast(TruncDate("author__birthday"), output_field=CharField()),
                none_attribute_value=Value(None),  # it will treat this as a JSON null
            )
        )
        self.assertDictEqual(queryset.first().author_json, author_json_value)
        dataset = resource.export(queryset=queryset)
        self.assertEqual(dataset.dict[0]["Author Name"], "Ian Fleming")
        self.assertEqual(dataset.dict[0]["Author Birthdate"], "1908-05-28")
        self.assertEqual(dataset.dict[0]["Custom Attribute"], "")

        queryset = queryset.values("author_json")
        self.assertDictEqual(queryset.first(), {"author_json": author_json_value})
        dataset = resource.export(queryset=queryset)
        self.assertEqual(dataset.dict[0]["Author Name"], "Ian Fleming")
        self.assertEqual(dataset.dict[0]["Author Birthdate"], "1908-05-28")
        self.assertEqual(dataset.dict[0]["Custom Attribute"], "")

        author_json_value["birthdate"] = None
        author_json_value.pop("none_attribute_value")
        queryset = EBook.objects.annotate(
            author_json=JSONObject(name="author__name", birthdate=Value(None))
        )
        self.assertDictEqual(queryset.first().author_json, author_json_value)
        dataset = resource.export(queryset=queryset)
        self.assertEqual(dataset.dict[0]["Author Name"], "Ian Fleming")
        self.assertEqual(dataset.dict[0]["Author Birthdate"], "")
        self.assertEqual(dataset.dict[0]["Custom Attribute"], "")


class IsManyToManyPathTest(TestCase):
    def test_paths(self):
        self.assertTrue(_is_many_to_many_path(Book, "categories"))
        self.assertFalse(_is_many_to_many_path(Book, "author"))
        self.assertFalse(_is_many_to_many_path(Book, "missing"))
        self.assertFalse(_is_many_to_many_path(Book, "name__categories"))


class NonModelResourceExportTest(TestCase):
    def test_export_queryset_is_not_prefetched(self):
        class _Resource(Resource):
            name = Field(attribute="name")

        Book.objects.create(name="Some book")
        with mock.patch.object(QuerySet, "prefetch_related") as prefetch:
            dataset = _Resource().export(queryset=Book.objects.all())
        prefetch.assert_not_called()
        self.assertEqual(dataset.dict[0]["name"], "Some book")
