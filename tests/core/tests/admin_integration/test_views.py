import django
from core.tests.admin_integration.mixins import AdminTestMixin
from django.contrib import admin
from django.contrib.admin.options import ModelAdmin
from django.contrib.auth.models import User
from django.test import RequestFactory
from django.test.testcases import TestCase

from import_export.admin import ImportExportMixinBase


class MockModelAdmin(ImportExportMixinBase, ModelAdmin):
    change_list_template = "admin/import_export/change_list.html"


class TestChangeListView(AdminTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.model_admin = MockModelAdmin(User, admin.site)

    def test_changelist_view_context(self):
        # ImportExportMixinBase declares no import_export_change_list_template,
        # so the response must be left as Django produced it.
        request = self.factory.get("/admin/")
        request.user = self.user

        response = self.model_admin.changelist_view(request)

        # Render will throw an exception if the default for {% extends %} is not set
        response.render()

        self.assertEqual(response.template_name, MockModelAdmin.change_list_template)
        self.assertNotIn("ie_base_change_list_template", response.context_data)
        self.assertContains(
            response, '<a href="/admin/">Django administration</a>', html=True
        )


class TestBreadcrumbs(AdminTestMixin, TestCase):
    # Django 6.1 renders admin breadcrumbs as an <ol> and styles only
    # ol.breadcrumbs; earlier versions use a <div> (issue 2236)

    def assert_breadcrumbs(self, url, last):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        changelist_link = '<a href="/admin/core/book/">Books</a>'
        if django.VERSION >= (6, 1):
            self.assertContains(response, '<ol class="breadcrumbs">')
            self.assertNotContains(response, '<div class="breadcrumbs">')
            self.assertContains(response, f"<li>{changelist_link}</li>", html=True)
            self.assertContains(
                response, f'<li aria-current="page">{last}</li>', html=True
            )
        else:
            self.assertContains(response, '<div class="breadcrumbs">')
            self.assertNotContains(response, '<ol class="breadcrumbs">')
            self.assertNotContains(response, '<li aria-current="page">')
            self.assertContains(response, changelist_link, html=True)
            self.assertRegex(response.content.decode(), rf"&rsaquo;\s+{last}\s+</div>")

    def test_import_breadcrumbs(self):
        self.assert_breadcrumbs(self.book_import_url, "Import")

    def test_export_breadcrumbs(self):
        self.assert_breadcrumbs(self.book_export_url, "Export")
