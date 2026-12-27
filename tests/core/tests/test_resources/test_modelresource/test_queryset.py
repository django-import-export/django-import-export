from unittest import mock

import tablib
from core.models import Book, Category
from core.tests.resources import BookResource
from django.test import TestCase


class QuerysetHandlingTest(TestCase):
    def setUp(self):
        self.resource = BookResource()
        self.book = Book.objects.create(name="Some book")
        self.dataset = tablib.Dataset(headers=["id", "name", "author_email", "price"])
        row = [self.book.pk, "Some book", "test@example.com", "10.25"]
        self.dataset.append(row)

    def test_iter_queryset(self):
        qs = Book.objects.all()
        with mock.patch.object(qs, "iterator") as mocked_method:
            list(self.resource.iter_queryset(qs))
            mocked_method.assert_called_once_with(chunk_size=100)

    def test_iter_queryset_prefetch_unordered(self):
        qsu = Book.objects.prefetch_related("categories").all()
        qso = qsu.order_by("pk").all()
        with mock.patch.object(qsu, "order_by") as mocked_method:
            mocked_method.return_value = qso
            list(self.resource.iter_queryset(qsu))
            mocked_method.assert_called_once_with("pk")

    def test_iter_queryset_prefetch_ordered(self):
        qs = Book.objects.prefetch_related("categories").order_by("-pk").all()
        with mock.patch.object(qs, "order_by") as order_by:
            with mock.patch.object(qs, "iterator") as iterator:
                list(self.resource.iter_queryset(qs))
        order_by.assert_not_called()
        iterator.assert_called_once_with(chunk_size=100)

    def test_iter_queryset_prefetch_model_ordering(self):
        first = Book.objects.create(name="Another book")
        with mock.patch.object(Book._meta, "ordering", ["name"]):
            qs = Book.objects.prefetch_related("categories")
            self.assertEqual([first, self.book], list(self.resource.iter_queryset(qs)))

    def test_evaluated_prefetch_model_ordering_uses_cache(self):
        with mock.patch.object(Book._meta, "ordering", ["name"]):
            qs = Book.objects.prefetch_related("categories")
            list(qs)
            with self.assertNumQueries(0):
                self.assertEqual([self.book], list(self.resource.iter_queryset(qs)))

    def test_iter_queryset_prefetch_chunk_size(self):
        class B(BookResource):
            class Meta:
                chunk_size = 1000

        qs = Book.objects.prefetch_related("categories").order_by("pk").all()
        with mock.patch.object(qs, "iterator") as iterator:
            list(B().iter_queryset(qs))
        iterator.assert_called_once_with(chunk_size=1000)

    def test_iter_queryset_prefetch_sliced(self):
        Book.objects.create(name="Another book")
        qs = Book.objects.prefetch_related("categories").order_by("pk")[:1]
        self.assertEqual([self.book], list(self.resource.iter_queryset(qs)))

        unordered = Book.objects.prefetch_related("categories")[:5]
        self.assertEqual(2, len(list(self.resource.iter_queryset(unordered))))

    def test_iter_queryset_prefetch_runs_once_per_chunk(self):
        class B(BookResource):
            class Meta:
                chunk_size = 2

        category = Category.objects.create(name="Fiction")
        books = [self.book] + [Book.objects.create(name=f"Book {i}") for i in range(4)]
        for book in books:
            book.categories.add(category)
        qs = Book.objects.prefetch_related("categories")

        # 1 query for the books, 1 prefetch per chunk of 2: no COUNT, no OFFSET
        with self.assertNumQueries(4):
            exported = [
                (book.pk, [c.name for c in book.categories.all()])
                for book in B().iter_queryset(qs)
            ]
        self.assertEqual([(b.pk, ["Fiction"]) for b in books], exported)

    def test_iter_queryset_evaluated_prefetch_uses_cache(self):
        qs = Book.objects.prefetch_related("categories").order_by("pk")
        list(qs)
        qs[0].name = "Changed in Python"
        with self.assertNumQueries(0):
            exported = list(self.resource.iter_queryset(qs))
        self.assertEqual(["Changed in Python"], [book.name for book in exported])
