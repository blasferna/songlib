from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from app import views

router = DefaultRouter()
router.register(r"setlistsongs", views.SetListSongViewSet)


urlpatterns = [
    # Auth
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(redirect_authenticated_user=True),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/register/", views.register_view, name="register"),
    # Organizations
    path("organizations/", views.organization_list, name="organization_list"),
    path(
        "organizations/create/",
        views.organization_create,
        name="organization_create",
    ),
    path(
        "organizations/<int:pk>/edit/",
        views.organization_edit,
        name="organization_edit",
    ),
    path(
        "organizations/<int:pk>/delete/",
        views.organization_delete,
        name="organization_delete",
    ),
    path(
        "organizations/switch/<int:pk>/",
        views.organization_switch,
        name="organization_switch",
    ),
    path(
        "organizations/<int:pk>/members/",
        views.organization_members,
        name="organization_members",
    ),
    path(
        "organizations/<int:pk>/members/add/",
        views.organization_add_member,
        name="organization_add_member",
    ),
    path(
        "organizations/<int:pk>/members/<int:user_id>/remove/",
        views.organization_remove_member,
        name="organization_remove_member",
    ),
    path(
        "organizations/<int:pk>/members/<int:user_id>/role/",
        views.organization_change_role,
        name="organization_change_role",
    ),
    # Songs
    path("songs/", views.song_list, name="song_list"),
    path("songs/create/", views.song_create, name="song_create"),
    path("songs/<int:pk>/", views.song_detail, name="song_detail"),
    path("songs/<int:pk>/edit/", views.song_edit, name="song_edit"),
    path("songs/<int:pk>/delete/", views.song_delete, name="song_delete"),
    path("songs/<int:pk>/print/", views.song_print, name="song_print"),
    path("songs/<int:pk>/reader/", views.song_reader, name="song_reader"),
    path(
        "songs/<int:pk>/reader/sw.js",
        views.setlist_reader_sw,
        name="song_reader_sw",
    ),
    path("songs/search/", views.song_search_api, name="song_search_api"),
    path("users/search/", views.user_search_api, name="user_search_api"),
    # Categories
    path("categories/", views.category_list, name="category_list"),
    path("categories/<int:pk>/edit/", views.category_edit, name="category_edit"),
    path(
        "categories/<int:pk>/delete/",
        views.category_delete,
        name="category_delete",
    ),
    # Tags
    path("tags/", views.tag_list, name="tag_list"),
    path("tags/<int:pk>/edit/", views.tag_edit, name="tag_edit"),
    path("tags/<int:pk>/delete/", views.tag_delete, name="tag_delete"),
    path("tags/search/", views.tag_search_api, name="tag_search_api"),
    # Set Lists
    path("setlists/", views.setlist_list, name="setlist_list"),
    path("setlists/create/", views.setlist_create, name="setlist_create"),
    path("setlists/<int:pk>/edit/", views.setlist_edit, name="setlist_edit"),
    path("setlists/<int:pk>/delete/", views.setlist_delete, name="setlist_delete"),
    path(
        "setlists/<int:pk>/add-song/",
        views.setlist_add_song,
        name="setlist_add_song",
    ),
    path(
        "setlists/<int:pk>/remove-song/<int:song_pk>/",
        views.setlist_remove_song,
        name="setlist_remove_song",
    ),
    path(
        "setlists/<int:pk>/reorder/",
        views.setlist_reorder,
        name="setlist_reorder",
    ),
    # Existing public views
    path("setlist/<int:setlist_id>/", views.setlist_detail, name="setlist_detail"),
    path(
        "setlist/<int:setlist_id>/export.txt",
        views.setlist_export_txt,
        name="setlist_export_txt",
    ),
    path(
        "setlist/<int:setlist_id>/reader/",
        views.setlist_reader,
        name="setlist_reader",
    ),
    path(
        "setlist/<int:setlist_id>/reader/sw.js",
        views.setlist_reader_sw,
        name="setlist_reader_sw",
    ),
    # Recordings
    path("recordings/", views.recording_list, name="recording_list"),
    path("recordings/upload/", views.recording_upload, name="recording_upload"),
    path(
        "recordings/<int:pk>/upload-local/",
        views.recording_upload_local,
        name="recording_upload_local",
    ),
    path(
        "recordings/<int:pk>/complete/",
        views.recording_complete,
        name="recording_complete",
    ),
    path("recordings/<int:pk>/stream/", views.recording_stream, name="recording_stream"),
    path("recordings/<int:pk>/edit/", views.recording_edit, name="recording_edit"),
    path("recordings/<int:pk>/delete/", views.recording_delete, name="recording_delete"),
    # Share links (secret, revocable, public)
    path("share/create/", views.sharelink_create, name="sharelink_create"),
    path("share/<str:token>/revoke/", views.sharelink_revoke, name="sharelink_revoke"),
    path("share/<str:token>/", views.share_detail, name="share_detail"),
    path(
        "share/<str:token>/play/<int:rec_pk>/",
        views.share_stream,
        name="share_stream",
    ),
    # API & Admin
    path("api/", include(router.urls)),
    path("admin/", admin.site.urls),
    # Root redirect
    path("", views.song_list),
]
