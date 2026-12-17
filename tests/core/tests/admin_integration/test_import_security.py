import os
import tempfile
import time
from unittest.mock import patch

from core.admin import AuthorAdmin, BookAdmin
from core.models import Author, Book, EBook
from core.tests.admin_integration.mixins import AdminTestMixin
from django.contrib import admin
from django.contrib.auth.models import User
from django.core import signing
from django.test import RequestFactory
from django.test.testcases import TestCase
from django.test.utils import override_settings
from django.utils.translation import gettext_lazy as _

from import_export.tmp_storages import CacheStorage, MediaStorage, TempFolderStorage


class ImportAdminSecurityTests(AdminTestMixin, TestCase):
    unverified_msg = "The uploaded import file could not be verified, or the import"

    def test_csrf(self):
        self._get_url_response(self.book_process_import_url, expected_status_code=405)

    def test_import_file_name_in_tempdir(self):
        # 65 - import_file_name form field can be use to access the filesystem
        import_file_name = os.path.join(
            os.path.dirname(__file__), os.path.pardir, "exports", "books.csv"
        )
        data = {
            "format": "0",
            "import_file_name": import_file_name,
            "original_file_name": "books.csv",
        }
        self._prepend_form_prefix(data)
        with self.assertLogs("django.security.import_export", level="WARNING"):
            response = self._post_url_response(
                self.book_process_import_url, data, follow=True
            )
        self.assertRedirects(response, self.book_import_url)
        self.assertContains(response, self.unverified_msg)
        self.assertEqual(0, Book.objects.count())

    def test_import_buttons_visible_without_add_permission(self):
        # When using ImportMixin, users should be able to see the import button
        # without add permission (to be consistent with ImportExportMixin)

        original = AuthorAdmin.has_add_permission
        AuthorAdmin.has_add_permission = lambda self, request: False
        response = self._get_url_response(self.core_author_url)
        AuthorAdmin.has_add_permission = original

        self.assertContains(response, _("Import"))
        self.assertTemplateUsed(response, self.change_list_url)

    def test_import_export_buttons_visible_without_add_permission(self):
        # issue 38 - Export button not visible when no add permission
        original = BookAdmin.has_add_permission
        BookAdmin.has_add_permission = lambda self, request: False
        response = self._get_url_response(self.book_import_url)
        BookAdmin.has_add_permission = original

        self.assertContains(response, _("Export"))
        self.assertContains(response, _("Import"))


class ImportFileNameSignatureTests(AdminTestMixin, TestCase):
    """
    The 'import_file_name' value submitted to process_import() must be the
    value which import_action() issued to the same user for the same model.
    (GHSA-vf4g-4fvh-jffc)
    """

    fixtures = ["author"]

    unverified_msg = "The uploaded import file could not be verified, or the import"
    success_msg = "Import finished: 1 new, 0 updated, 0 deleted and 0 skipped books."
    author_import_url = "/admin/core/author/import/"
    author_process_import_url = "/admin/core/author/process_import/"

    def _upload(self):
        """
        Upload a file, and return the confirm form values and the full path of
        the file in tmp storage.  The file is removed after the test if the
        import is not confirmed.
        """
        response = self._do_import_post(self.book_import_url, "books.csv")
        self.assertEqual(200, response.status_code)
        full_path = os.path.join(
            tempfile.gettempdir(), self._get_tmp_storage_name(response)
        )
        self.addCleanup(self._remove_if_exists, full_path)
        return dict(response.context["confirm_form"].initial), full_path

    def _remove_if_exists(self, path):
        if os.path.isfile(path):
            os.remove(path)

    def _post(self, url, data, **kwargs):
        data = dict(data)
        self._prepend_form_prefix(data)
        return self._post_url_response(url, data, **kwargs)

    def _assert_rejected(self, data, url=None, import_url=None):
        with self.assertLogs("django.security.import_export", level="WARNING"):
            response = self._post(
                url or self.book_process_import_url, data, follow=True
            )
        self.assertRedirects(response, import_url or self.book_import_url)
        self.assertContains(response, self.unverified_msg)
        # the user is returned to the import form, not the confirm form
        self.assertNotIn("confirm_form", response.context)
        self.assertEqual(0, Book.objects.count())

    def _login_other_user(self):
        other = User.objects.create_user("other", "other@example.com", "password")
        other.is_staff = True
        other.is_superuser = True
        other.save()
        self.client.logout()
        self.client.login(username="other", password="password")

    def test_confirm_form_file_name_is_signed(self):
        response = self._do_import_post(self.book_import_url, "books.csv")
        data = dict(response.context["confirm_form"].initial)
        name = self._get_tmp_storage_name(response)
        self.assertTrue(name.startswith(TempFolderStorage.FILE_PREFIX))
        full_path = os.path.join(tempfile.gettempdir(), name)
        self.assertTrue(os.path.isfile(full_path))
        # the signed value is rendered in the form, and not the name
        self.assertContains(response, 'value="%s"' % data["import_file_name"])
        self.assertNotContains(response, name)

        response = self._post(self.book_process_import_url, data, follow=True)
        self.assertContains(response, self.success_msg)
        self.assertFalse(os.path.isfile(full_path))

    def test_unsigned_name_of_unrelated_file_rejected(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv") as f:
            f.write("id,name\n999,Injected\n")
            f.flush()
            data = {
                "format": "0",
                "import_file_name": os.path.basename(f.name),
                "original_file_name": "books.csv",
            }
            self._assert_rejected(data)
            self.assertTrue(os.path.isfile(f.name))

    def test_unsigned_name_of_pending_import_rejected(self):
        data, full_path = self._upload()
        data["import_file_name"] = os.path.basename(full_path)
        self._assert_rejected(data)
        self.assertTrue(os.path.isfile(full_path))

    def test_tampered_name_rejected(self):
        data, full_path = self._upload()
        data["import_file_name"] = "x" + data["import_file_name"]
        self._assert_rejected(data)
        self.assertTrue(os.path.isfile(full_path))

    def test_other_user_cannot_confirm_import(self):
        data, full_path = self._upload()
        self._login_other_user()
        self._assert_rejected(data)
        self.assertTrue(os.path.isfile(full_path))

    def test_name_issued_for_another_model_rejected(self):
        author_count = Author.objects.count()
        data, full_path = self._upload()
        self._assert_rejected(
            data,
            url=self.author_process_import_url,
            import_url=self.author_import_url,
        )
        self.assertTrue(os.path.isfile(full_path))
        self.assertEqual(author_count, Author.objects.count())

    def test_signed_value_which_is_not_a_string_rejected(self):
        data = {
            "format": "0",
            "import_file_name": signing.dumps(
                ["a"], salt=f"import_export.import_file_name:core.book:{self.user.pk}"
            ),
            "original_file_name": "books.csv",
        }
        self._assert_rejected(data)

    @override_settings(
        IMPORT_EXPORT_TMP_STORAGE_CLASS="import_export.tmp_storages.CacheStorage"
    )
    def test_unsigned_cache_key_rejected(self):
        tmp_storage = CacheStorage()
        tmp_storage.save(b"id,name\n999,Injected\n")
        self.addCleanup(tmp_storage.remove)
        data = {
            "format": "0",
            "import_file_name": tmp_storage.name,
            "original_file_name": "books.csv",
        }
        self._assert_rejected(data)
        self.assertIsNotNone(CacheStorage(name=tmp_storage.name).read())

    @override_settings(
        IMPORT_EXPORT_TMP_STORAGE_CLASS="import_export.tmp_storages.MediaStorage"
    )
    def test_unsigned_media_storage_name_rejected(self):
        tmp_storage = MediaStorage()
        tmp_storage.save(b"id,name\n999,Injected\n")
        self.addCleanup(tmp_storage.remove)
        data = {
            "format": "0",
            "import_file_name": tmp_storage.name,
            "original_file_name": "books.csv",
        }
        self._assert_rejected(data)
        self.assertTrue(tmp_storage._storage.exists(tmp_storage.get_full_path()))

    def test_name_is_signed_if_get_confirm_form_initial_is_overridden(self):
        # a subclass which does not call super() still gets a signed name
        def get_confirm_form_initial(admin_self, request, import_form):
            if import_form is None:
                return {}
            import_file = import_form.cleaned_data["import_file"]
            return {
                "import_file_name": import_file.tmp_storage_name,
                "original_file_name": import_file.name,
                "format": import_form.cleaned_data["format"],
                "resource": import_form.cleaned_data.get("resource", ""),
            }

        with patch.object(
            BookAdmin, "get_confirm_form_initial", get_confirm_form_initial
        ):
            response = self._do_import_post(self.book_import_url, "books.csv")
            data = dict(response.context["confirm_form"].initial)
            name = self._get_tmp_storage_name(response)
            self.assertNotEqual(name, data["import_file_name"])

            response = self._post(self.book_process_import_url, data, follow=True)
        self.assertContains(response, self.success_msg)

    def test_custom_confirm_form_resubmitted_after_validation_error(self):
        # the signed value survives the confirm form being rendered again
        author_id = Author.objects.first().id
        response = self._do_import_post(
            self.ebook_import_url, "books.csv", data={"author": author_id}
        )
        data = dict(response.context["confirm_form"].initial)
        token = data["import_file_name"]

        del data["author"]
        response = self._post(self.ebook_process_import_url, data)
        self.assertFalse(response.context["confirm_form"].is_valid())
        self.assertContains(response, 'value="%s"' % token)
        self.assertEqual(0, EBook.objects.count())

        data["author"] = author_id
        response = self._post(self.ebook_process_import_url, data, follow=True)
        self.assertContains(response, "Import finished: 1 new")
        self.assertEqual(1, EBook.objects.count())

    def test_expired_name_rejected(self):
        data, full_path = self._upload()
        future = time.time() + BookAdmin.import_file_name_max_age + 60
        with patch("django.core.signing.time.time", return_value=future):
            self._assert_rejected(data)
        self.assertTrue(os.path.isfile(full_path))

    def test_name_does_not_expire_if_max_age_is_none(self):
        data, full_path = self._upload()
        future = time.time() + BookAdmin.import_file_name_max_age + 60
        with patch.object(BookAdmin, "import_file_name_max_age", None):
            with patch("django.core.signing.time.time", return_value=future):
                response = self._post(self.book_process_import_url, data, follow=True)
        self.assertContains(response, self.success_msg)
        self.assertFalse(os.path.isfile(full_path))

    def test_storage_name_which_is_not_a_string(self):
        # a custom storage class can use a name which is not a string
        request = RequestFactory().get(self.book_import_url)
        request.user = self.user
        model_admin = BookAdmin(Book, admin.site)
        value = model_admin._sign_import_file_name(request, 123)
        self.assertEqual("123", model_admin._unsign_import_file_name(request, value))
