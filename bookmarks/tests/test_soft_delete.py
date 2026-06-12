from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status

from bookmarks.models import Bookmark, BookmarkSearch, FeedToken
from bookmarks.services.bookmarks import (
    create_bookmark,
    delete_bookmarks,
    delete_bookmarks_permanently,
    restore_bookmarks,
)
from bookmarks.tests.helpers import BookmarkFactoryMixin, LinkdingApiTestCase


class SoftDeleteServiceTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()

    def test_delete_bookmarks_sets_deleted_flag(self):
        bookmark = self.setup_bookmark()
        delete_bookmarks([bookmark.id], self.user)

        bookmark.refresh_from_db()
        self.assertTrue(bookmark.deleted)
        self.assertIsNotNone(bookmark.date_deleted)

    def test_delete_bookmarks_does_not_remove_from_db(self):
        bookmark = self.setup_bookmark()
        delete_bookmarks([bookmark.id], self.user)

        self.assertTrue(Bookmark.objects.filter(id=bookmark.id).exists())

    def test_restore_bookmarks_clears_deleted_flag(self):
        bookmark = self.setup_bookmark()
        delete_bookmarks([bookmark.id], self.user)
        restore_bookmarks([bookmark.id], self.user)

        bookmark.refresh_from_db()
        self.assertFalse(bookmark.deleted)
        self.assertIsNone(bookmark.date_deleted)

    def test_delete_bookmarks_permanently_removes_from_db(self):
        bookmark = self.setup_bookmark()
        bookmark_id = bookmark.id
        delete_bookmarks([bookmark_id], self.user)
        delete_bookmarks_permanently([bookmark_id], self.user)

        self.assertFalse(Bookmark.objects.filter(id=bookmark_id).exists())

    def test_delete_bookmarks_permanently_does_not_delete_non_deleted(self):
        bookmark = self.setup_bookmark()
        bookmark_id = bookmark.id
        # Try to permanently delete without soft-deleting first
        delete_bookmarks_permanently([bookmark_id], self.user)

        # Should still exist since it wasn't soft-deleted
        self.assertTrue(Bookmark.objects.filter(id=bookmark_id).exists())

    def test_re_add_url_after_soft_delete_creates_new_bookmark(self):
        url = "https://example.com/same-url"
        bookmark = self.setup_bookmark(url=url)
        original_id = bookmark.id
        delete_bookmarks([original_id], self.user)

        # Re-add the same URL
        new_bookmark = Bookmark(url=url)
        new_bookmark = create_bookmark(new_bookmark, "", self.user)

        # Should create a new bookmark, not update the deleted one
        self.assertNotEqual(new_bookmark.id, original_id)
        self.assertFalse(new_bookmark.deleted)

        # The deleted bookmark should still be deleted
        old = Bookmark.objects.get(id=original_id)
        self.assertTrue(old.deleted)


class SoftDeleteSignalTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()

    @override_settings(LD_PREVIEW_FOLDER="/tmp/test_previews")
    @patch("bookmarks.models.os.path.isfile", return_value=True)
    @patch("bookmarks.models.os.remove")
    def test_post_delete_signal_fires_on_permanent_delete(self, mock_remove, mock_isfile):
        bookmark = self.setup_bookmark(preview_image_file="test_preview.png")
        bookmark_id = bookmark.id

        # Soft delete - should NOT trigger post_delete signal
        delete_bookmarks([bookmark_id], self.user)
        mock_remove.assert_not_called()

        # Permanent delete - should trigger post_delete signal
        delete_bookmarks_permanently([bookmark_id], self.user)
        # The signal tries to remove the preview image file
        mock_remove.assert_called_once()


class SoftDeleteQueryTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()

    def test_query_existing_excludes_deleted_bookmarks(self):
        url = "https://example.com/test"
        bookmark = self.setup_bookmark(url=url)
        delete_bookmarks([bookmark.id], self.user)

        result = Bookmark.query_existing(self.user, url)
        self.assertEqual(result.count(), 0)

    def test_base_query_excludes_deleted_bookmarks(self):
        from bookmarks import queries

        active = self.setup_bookmark(title="Active Bookmark")
        deleted = self.setup_bookmark(title="Deleted Bookmark")
        delete_bookmarks([deleted.id], self.user)

        search = BookmarkSearch()
        qs = queries.query_bookmarks(self.user, self.user.profile, search)
        ids = list(qs.values_list("id", flat=True))

        self.assertIn(active.id, ids)
        self.assertNotIn(deleted.id, ids)

    def test_archived_query_excludes_deleted_bookmarks(self):
        from bookmarks import queries

        archived_active = self.setup_bookmark(
            title="Archived Active", is_archived=True
        )
        archived_deleted = self.setup_bookmark(
            title="Archived Deleted", is_archived=True
        )
        delete_bookmarks([archived_deleted.id], self.user)

        search = BookmarkSearch()
        qs = queries.query_archived_bookmarks(self.user, self.user.profile, search)
        ids = list(qs.values_list("id", flat=True))

        self.assertIn(archived_active.id, ids)
        self.assertNotIn(archived_deleted.id, ids)

    def test_shared_query_excludes_deleted_bookmarks(self):
        from bookmarks import queries

        self.user.profile.enable_sharing = True
        self.user.profile.save()

        shared_active = self.setup_bookmark(title="Shared Active", shared=True)
        shared_deleted = self.setup_bookmark(title="Shared Deleted", shared=True)
        delete_bookmarks([shared_deleted.id], self.user)

        search = BookmarkSearch()
        qs = queries.query_shared_bookmarks(
            self.user, self.user.profile, search, False
        )
        ids = list(qs.values_list("id", flat=True))

        self.assertIn(shared_active.id, ids)
        self.assertNotIn(shared_deleted.id, ids)

    def test_trash_query_returns_only_deleted(self):
        from bookmarks import queries

        active = self.setup_bookmark(title="Active")
        deleted = self.setup_bookmark(title="Deleted")
        delete_bookmarks([deleted.id], self.user)

        search = BookmarkSearch()
        qs = queries.query_trash_bookmarks(self.user, self.user.profile, search)
        ids = list(qs.values_list("id", flat=True))

        self.assertNotIn(active.id, ids)
        self.assertIn(deleted.id, ids)

    def test_search_excludes_deleted_bookmarks(self):
        from bookmarks import queries

        self.setup_bookmark(title="FindMe Active")
        deleted = self.setup_bookmark(title="FindMe Deleted")
        delete_bookmarks([deleted.id], self.user)

        search = BookmarkSearch(q="FindMe")
        qs = queries.query_bookmarks(self.user, self.user.profile, search)
        titles = list(qs.values_list("title", flat=True))

        self.assertIn("FindMe Active", titles)
        self.assertNotIn("FindMe Deleted", titles)


class SoftDeleteFeedTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.feed_token = FeedToken.objects.create(user=self.user)

    def test_feed_excludes_deleted_bookmarks(self):
        self.setup_bookmark(title="Feed Active")
        deleted = self.setup_bookmark(title="Feed Deleted")
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(
            reverse("linkding:feeds.all", args=[self.feed_token.key])
        )
        content = response.content.decode()

        self.assertIn("Feed Active", content)
        self.assertNotIn("Feed Deleted", content)

    def test_shared_feed_excludes_deleted_bookmarks(self):
        self.user.profile.enable_sharing = True
        self.user.profile.save()

        self.setup_bookmark(title="Shared Feed Active", shared=True)
        deleted = self.setup_bookmark(title="Shared Feed Deleted", shared=True)
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(
            reverse("linkding:feeds.shared", args=[self.feed_token.key])
        )
        content = response.content.decode()

        self.assertIn("Shared Feed Active", content)
        self.assertNotIn("Shared Feed Deleted", content)


class SoftDeleteSharedViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.user.profile.enable_sharing = True
        self.user.profile.enable_public_sharing = True
        self.user.profile.save()

    def test_shared_view_excludes_deleted_bookmarks(self):
        self.client.login(username="testuser", password="password123")

        self.setup_bookmark(title="SharedView Active", shared=True)
        deleted = self.setup_bookmark(title="SharedView Deleted", shared=True)
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmarks.shared"))
        content = response.content.decode()

        self.assertIn("SharedView Active", content)
        self.assertNotIn("SharedView Deleted", content)


class SoftDeleteApiTestCase(LinkdingApiTestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.mock_assets_upload_snapshot_patcher = patch(
            "bookmarks.services.assets.upload_snapshot",
        )
        self.mock_assets_upload_snapshot_patcher.start()
        self.authenticate()

    def tearDown(self):
        self.mock_assets_upload_snapshot_patcher.stop()

    def test_list_excludes_deleted_bookmarks(self):
        self.setup_bookmark(title="API Active")
        deleted = self.setup_bookmark(title="API Deleted")
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmark-list"))
        titles = [b["title"] for b in response.data["results"]]

        self.assertIn("API Active", titles)
        self.assertNotIn("API Deleted", titles)

    def test_archived_excludes_deleted_bookmarks(self):
        self.setup_bookmark(title="Archived API Active", is_archived=True)
        deleted = self.setup_bookmark(title="Archived API Deleted", is_archived=True)
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmark-archived"))
        titles = [b["title"] for b in response.data["results"]]

        self.assertIn("Archived API Active", titles)
        self.assertNotIn("Archived API Deleted", titles)

    def test_shared_excludes_deleted_bookmarks(self):
        self.user.profile.enable_sharing = True
        self.user.profile.save()

        self.setup_bookmark(title="Shared API Active", shared=True)
        deleted = self.setup_bookmark(title="Shared API Deleted", shared=True)
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmark-shared"))
        titles = [b["title"] for b in response.data["results"]]

        self.assertIn("Shared API Active", titles)
        self.assertNotIn("Shared API Deleted", titles)

    def test_trash_list_returns_deleted_bookmarks(self):
        active = self.setup_bookmark(title="Trash API Active")
        deleted = self.setup_bookmark(title="Trash API Deleted")
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmark_trash-list"))
        titles = [b["title"] for b in response.data["results"]]

        self.assertNotIn("Trash API Active", titles)
        self.assertIn("Trash API Deleted", titles)

    def test_trash_restore(self):
        bookmark = self.setup_bookmark(title="To Restore")
        delete_bookmarks([bookmark.id], self.user)

        url = reverse("linkding:bookmark_trash-restore", args=[bookmark.id])
        response = self.client.post(url)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

        bookmark.refresh_from_db()
        self.assertFalse(bookmark.deleted)
        self.assertIsNone(bookmark.date_deleted)

    def test_trash_permanent_delete(self):
        bookmark = self.setup_bookmark(title="To Permanent Delete")
        bookmark_id = bookmark.id
        delete_bookmarks([bookmark_id], self.user)

        url = reverse("linkding:bookmark_trash-detail", args=[bookmark_id])
        response = self.client.delete(url)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Bookmark.objects.filter(id=bookmark_id).exists())

    def test_trash_restore_nonexistent(self):
        url = reverse("linkding:bookmark_trash-restore", args=[99999])
        response = self.client.post(url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_trash_permanent_delete_non_deleted(self):
        # A non-deleted bookmark should not be accessible via trash endpoint
        bookmark = self.setup_bookmark(title="Not Deleted")
        url = reverse("linkding:bookmark_trash-detail", args=[bookmark.id])
        response = self.client.delete(url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)


class SoftDeleteViewTestCase(TestCase, BookmarkFactoryMixin):
    def setUp(self):
        self.get_or_create_test_user()
        self.client.login(username="testuser", password="password123")

    def test_trash_view_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("linkding:bookmarks.trash"))
        self.assertEqual(response.status_code, 302)

    def test_trash_view_shows_deleted_bookmarks(self):
        active = self.setup_bookmark(title="View Active")
        deleted = self.setup_bookmark(title="View Deleted")
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmarks.trash"))
        content = response.content.decode()

        self.assertNotIn("View Active", content)
        self.assertIn("View Deleted", content)

    def test_bookmark_list_excludes_deleted(self):
        self.setup_bookmark(title="List Active")
        deleted = self.setup_bookmark(title="List Deleted")
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmarks.index"))
        content = response.content.decode()

        self.assertIn("List Active", content)
        self.assertNotIn("List Deleted", content)

    def test_archived_view_excludes_deleted(self):
        self.setup_bookmark(title="ArchivedView Active", is_archived=True)
        deleted = self.setup_bookmark(title="ArchivedView Deleted", is_archived=True)
        delete_bookmarks([deleted.id], self.user)

        response = self.client.get(reverse("linkding:bookmarks.archived"))
        content = response.content.decode()

        self.assertIn("ArchivedView Active", content)
        self.assertNotIn("ArchivedView Deleted", content)

    def test_bulk_delete_from_index_soft_deletes(self):
        b1 = self.setup_bookmark()
        b2 = self.setup_bookmark()

        self.client.post(
            reverse("linkding:bookmarks.index.action"),
            {
                "bulk_execute": "",
                "bulk_action": "bulk_delete",
                "bookmark_id": [str(b1.id), str(b2.id)],
            },
        )

        b1.refresh_from_db()
        b2.refresh_from_db()
        self.assertTrue(b1.deleted)
        self.assertTrue(b2.deleted)
