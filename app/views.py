import json
from types import SimpleNamespace

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from rest_framework import viewsets

from .chords import (
    process_chordpro,
    split_chord_lines_into_stanzas,
    split_lyrics_into_stanzas,
    strip_chords,
)
from .forms import (
    CategoryForm,
    MemberAddForm,
    OrganizationForm,
    RecordingForm,
    RegisterForm,
    SetListForm,
    SetListSongForm,
    SongForm,
    TagForm,
)
from .models import (
    RECORDING_KIND_CHOICES,
    VOICE_PART_CHOICES,
    Category,
    Membership,
    Organization,
    Recording,
    SetList,
    SetListSong,
    ShareLink,
    Song,
    Tag,
    UserProfile,
    order_setlist_recordings,
    sort_song_recordings,
)
from .serializers import SetListSongSerializer
from .storage import (
    is_s3,
    max_upload_bytes,
    normalize_audio_type,
    presigned_get,
    presigned_post,
    ranged_file_response,
)

SUPPORTED_PAGE_SIZES = ["A4", "letter", "legal"]


def _normalize_accent(text):
    """Remove diacritics for accent-insensitive search."""
    import unicodedata

    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()


# ─── Auth ───────────────────────────────────────────────────────────────────────


def register_view(request):
    if request.user.is_authenticated:
        return redirect("song_list")
    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            # Create a default personal organization
            org = Organization.objects.create(
                name=_("%(username)s's Organization") % {"username": user.username},
                created_by=user,
            )
            Membership.objects.create(user=user, organization=org, role="admin")
            profile, _created = UserProfile.objects.get_or_create(user=user)
            profile.active_organization = org
            profile.save()
            login(request, user)
            messages.success(request, _("Welcome! Your account has been created."))
            return redirect("song_list")
    else:
        form = RegisterForm()
    return render(request, "registration/register.html", {"form": form})


# ─── Songs ──────────────────────────────────────────────────────────────────────


@login_required
def song_list(request):
    org = request.active_organization
    qs = (
        Song.objects.filter(organization=org)
        .select_related("category")
        .prefetch_related("tags")
        .annotate(
            recording_count=Count(
                "recordings", filter=Q(recordings__status="ready"), distinct=True
            )
        )
    )
    q = request.GET.get("q", "").strip()
    category_id = request.GET.get("category", "")
    if q:
        q_norm = _normalize_accent(q)
        # Filter in Python for accent-insensitive search
        matching_pks = [
            s.pk
            for s in qs
            if q_norm in _normalize_accent(s.title)
            or q_norm in _normalize_accent(s.lyrics or "")
        ]
        qs = qs.filter(pk__in=matching_pks)
    if category_id:
        qs = qs.filter(category_id=category_id)
    qs = qs.order_by("title")
    paginator = Paginator(qs, 25)
    page = paginator.get_page(request.GET.get("page"))
    categories = Category.objects.filter(organization=org).order_by("name")
    return render(
        request,
        "app/song_list.html",
        {
            "page_obj": page,
            "q": q,
            "category_id": category_id,
            "categories": categories,
            "nav_active": "songs",
        },
    )


@login_required
def song_create(request):
    org = request.active_organization
    if request.method == "POST":
        form = SongForm(request.POST)
        form.instance.organization = org
        if form.is_valid():
            song = form.save(commit=False)
            song.organization = org
            song.save()
            form.save_m2m()
            messages.success(request, _("Song created."))
            return redirect("song_detail", pk=song.pk)
    else:
        form = SongForm()
    form.fields["category"].queryset = Category.objects.filter(organization=org)
    form.fields["tags"].queryset = Tag.objects.filter(organization=org)
    selected_tags = Tag.objects.filter(pk__in=request.POST.getlist("tags")) if request.method == "POST" else Tag.objects.none()
    return render(
        request, "app/song_form.html", {"form": form, "selected_tags": selected_tags, "nav_active": "songs"}
    )


@login_required
def song_edit(request, pk):
    org = request.active_organization
    song = get_object_or_404(Song, pk=pk, organization=org)
    if request.method == "POST":
        form = SongForm(request.POST, instance=song)
        if form.is_valid():
            form.save()
            messages.success(request, _("Song updated."))
            return redirect("song_detail", pk=song.pk)
    else:
        form = SongForm(instance=song)
    form.fields["category"].queryset = Category.objects.filter(organization=org)
    form.fields["tags"].queryset = Tag.objects.filter(organization=org)
    selected_tags = Tag.objects.filter(pk__in=request.POST.getlist("tags")) if request.method == "POST" else song.tags.all()
    return render(
        request,
        "app/song_form.html",
        {"form": form, "song": song, "selected_tags": selected_tags, "nav_active": "songs"},
    )


@login_required
def song_delete(request, pk):
    song = get_object_or_404(Song, pk=pk, organization=request.active_organization)
    if request.method == "POST":
        song.delete()
        messages.success(request, _("Song deleted."))
        return redirect("song_list")
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": song,
            "object_name": song.title,
            "cancel_url": "song_list",
            "nav_active": "songs",
        },
    )


@login_required
def song_print(request, pk):
    song = get_object_or_404(Song, pk=pk, organization=request.active_organization)
    include_chords = request.GET.get("chords") == "1"
    notation = request.GET.get("notation", "english")
    if notation not in ("english", "latin"):
        notation = "english"
    font_size = request.GET.get("fs", "15")
    try:
        font_size = max(10, min(30, int(font_size)))
    except (ValueError, TypeError):
        font_size = 15
    if include_chords:
        processed_lines = process_chordpro(
            song.lyrics,
            original_key=song.original_key,
            target_key=song.original_key,
            notation=notation,
        )
    else:
        processed_lines = None
    plain_lyrics = strip_chords(song.lyrics)
    return render(
        request,
        "app/song_print.html",
        {
            "song": song,
            "include_chords": include_chords,
            "processed_lines": processed_lines,
            "plain_lyrics": plain_lyrics,
            "notation": notation,
            "font_size": font_size,
            "font_size_up": min(30, font_size + 1),
            "font_size_down": max(10, font_size - 1),
            "chord_font_size": max(10, font_size - 2),
        },
    )


@login_required
def song_detail(request, pk):
    org = request.active_organization
    song = get_object_or_404(
        Song.objects.select_related("category").prefetch_related("tags"),
        pk=pk,
        organization=org,
    )
    notation = request.GET.get("notation", "english")
    if notation not in ("english", "latin"):
        notation = "english"
    recordings = sort_song_recordings(
        Recording.objects.ready()
        .filter(song=song, organization=org)
        .select_related("setlist", "song")
    )
    groups = []
    for key, label in RECORDING_KIND_CHOICES:
        items = [r for r in recordings if r.kind == key]
        if items:
            groups.append({"key": key, "label": label, "recordings": items})
    setlists = (
        SetList.objects.filter(songs__song=song, organization=org).distinct().order_by("-date")[:8]
    )
    return render(
        request,
        "app/song_detail.html",
        {
            "song": song,
            "processed_lines": process_chordpro(
                song.lyrics,
                original_key=song.original_key,
                target_key=song.original_key,
                notation=notation,
            ),
            "notation": notation,
            "groups": groups,
            "recordings": recordings,
            "tracks": [_track(r) for r in recordings],
            "setlists": setlists,
            "share_link": _active_share(song=song),
            "upload_config": _upload_config(song=song),
            "nav_active": "songs",
        },
    )


# ─── Categories ─────────────────────────────────────────────────────────────────


@login_required
def category_list(request):
    org = request.active_organization
    categories = Category.objects.filter(organization=org).annotate(song_count=Count("song")).order_by("name")
    form = CategoryForm()
    if request.method == "POST":
        form = CategoryForm(request.POST)
        if form.is_valid():
            cat = form.save(commit=False)
            cat.organization = org
            cat.save()
            messages.success(request, _("Category created."))
            return redirect("category_list")
    return render(
        request,
        "app/category_list.html",
        {"categories": categories, "form": form, "nav_active": "categories"},
    )


@login_required
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk, organization=request.active_organization)
    if request.method == "POST":
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            messages.success(request, _("Category updated."))
            return redirect("category_list")
    else:
        form = CategoryForm(instance=category)
    return render(
        request,
        "app/category_form.html",
        {"form": form, "category": category, "nav_active": "categories"},
    )


@login_required
def category_delete(request, pk):
    category = get_object_or_404(Category, pk=pk, organization=request.active_organization)
    song_count = category.song_set.count()
    if request.method == "POST":
        category.delete()
        messages.success(request, _("Category deleted."))
        return redirect("category_list")
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": category,
            "object_name": category.name,
            "cancel_url": "category_list",
            "warning": (
                _("This category has %(count)d song(s) that will also be deleted.")
                % {"count": song_count}
                if song_count
                else None
            ),
            "nav_active": "categories",
        },
    )


# ─── Tags ───────────────────────────────────────────────────────────────────────


@login_required
def tag_list(request):
    org = request.active_organization
    tags = Tag.objects.filter(organization=org).annotate(song_count=Count("song")).order_by("name")
    form = TagForm()
    if request.method == "POST":
        form = TagForm(request.POST)
        if form.is_valid():
            tag = form.save(commit=False)
            tag.organization = org
            tag.save()
            messages.success(request, _("Tag created."))
            return redirect("tag_list")
    return render(
        request,
        "app/tag_list.html",
        {"tags": tags, "form": form, "nav_active": "tags"},
    )


@login_required
def tag_edit(request, pk):
    tag = get_object_or_404(Tag, pk=pk, organization=request.active_organization)
    if request.method == "POST":
        form = TagForm(request.POST, instance=tag)
        if form.is_valid():
            form.save()
            messages.success(request, _("Tag updated."))
            return redirect("tag_list")
    else:
        form = TagForm(instance=tag)
    return render(
        request,
        "app/tag_form.html",
        {"form": form, "tag": tag, "nav_active": "tags"},
    )


@login_required
def tag_delete(request, pk):
    tag = get_object_or_404(Tag, pk=pk, organization=request.active_organization)
    if request.method == "POST":
        tag.delete()
        messages.success(request, _("Tag deleted."))
        return redirect("tag_list")
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": tag,
            "object_name": tag.name,
            "cancel_url": "tag_list",
            "nav_active": "tags",
        },
    )


# ─── Set Lists ──────────────────────────────────────────────────────────────────


@login_required
def setlist_list(request):
    org = request.active_organization
    setlists = (
        SetList.objects.filter(organization=org)
        .annotate(
            song_count=Count("songs", distinct=True),
            recording_count=Count(
                "recordings", filter=Q(recordings__status="ready"), distinct=True
            ),
        )
        .order_by("-date")
    )
    q = request.GET.get("q", "").strip()
    if q:
        q_norm = _normalize_accent(q)
        matching_pks = [
            sl.pk for sl in setlists if q_norm in _normalize_accent(sl.title)
        ]
        setlists = setlists.filter(pk__in=matching_pks)
    paginator = Paginator(setlists, 25)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "app/setlist_list.html",
        {"setlists": page_obj, "page_obj": page_obj, "q": q, "nav_active": "setlists"},
    )


@login_required
def setlist_create(request):
    org = request.active_organization
    if request.method == "POST":
        form = SetListForm(request.POST)
        if form.is_valid():
            sl = form.save(commit=False)
            sl.organization = org
            sl.save()
            messages.success(request, _("Set list created."))
            return redirect("setlist_edit", pk=sl.pk)
    else:
        form = SetListForm()
    return render(
        request,
        "app/setlist_form.html",
        {"form": form, "nav_active": "setlists"},
    )


@login_required
def setlist_edit(request, pk):
    org = request.active_organization
    setlist = get_object_or_404(SetList, pk=pk, organization=org)
    if request.method == "POST":
        form = SetListForm(request.POST, instance=setlist)
        if form.is_valid():
            form.save()
            messages.success(request, _("Set list updated."))
            return redirect("setlist_edit", pk=pk)
    else:
        form = SetListForm(instance=setlist)
    setlist_songs = setlist.songs.select_related("song").order_by("order")
    recordings = order_setlist_recordings(
        setlist, Recording.objects.ready().filter(setlist=setlist, organization=org)
    )
    return render(
        request,
        "app/setlist_form.html",
        {
            "form": form,
            "setlist": setlist,
            "setlist_songs": setlist_songs,
            "recordings": recordings,
            "tracks": [_track(r) for r in recordings],
            "share_link": _active_share(setlist=setlist),
            "upload_config": _upload_config(setlist=setlist),
            "recording_tab": request.GET.get("tab") == "recordings",
            "nav_active": "setlists",
        },
    )


@login_required
def setlist_delete(request, pk):
    setlist = get_object_or_404(SetList, pk=pk, organization=request.active_organization)
    if request.method == "POST":
        setlist.delete()
        messages.success(request, _("Set list deleted."))
        return redirect("setlist_list")
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": setlist,
            "object_name": setlist.title,
            "cancel_url": "setlist_list",
            "nav_active": "setlists",
        },
    )


@login_required
@require_POST
def setlist_add_song(request, pk):
    setlist = get_object_or_404(SetList, pk=pk, organization=request.active_organization)
    song_id = request.POST.get("song_id")
    chord = request.POST.get("chord", "")
    if not song_id:
        return JsonResponse({"error": "song_id required"}, status=400)
    song = get_object_or_404(Song, pk=song_id)
    max_order = setlist.songs.count()
    sls = SetListSong.objects.create(
        setlist=setlist,
        song=song,
        chord=chord or song.original_key,
        order=max_order + 1,
    )
    return JsonResponse(
        {
            "id": sls.id,
            "order": sls.order,
            "song_title": song.title,
            "chord": sls.chord,
            "font_size": sls.font_size,
            "page_break_after": sls.page_break_after,
        }
    )


@login_required
@require_POST
def setlist_remove_song(request, pk, song_pk):
    setlist = get_object_or_404(SetList, pk=pk, organization=request.active_organization)
    sls = get_object_or_404(SetListSong, pk=song_pk, setlist=setlist)
    sls.delete()
    # Re-order remaining
    for i, s in enumerate(setlist.songs.order_by("order"), start=1):
        if s.order != i:
            s.order = i
            s.save(update_fields=["order"])
    return JsonResponse({"ok": True})


@login_required
@require_POST
def setlist_reorder(request, pk):
    setlist = get_object_or_404(SetList, pk=pk, organization=request.active_organization)
    try:
        order = json.loads(request.body).get("order", [])
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    for i, song_id in enumerate(order, start=1):
        SetListSong.objects.filter(pk=song_id, setlist=setlist).update(order=i)
    return JsonResponse({"ok": True})


@login_required
def song_search_api(request):
    """JSON endpoint for song autocomplete."""
    org = request.active_organization
    q = request.GET.get("q", "").strip()
    songs = Song.objects.filter(organization=org).select_related("category").order_by("title")
    if q:
        q_norm = _normalize_accent(q)
        matching_pks = [
            s.pk for s in songs if q_norm in _normalize_accent(s.title)
        ]
        songs = songs.filter(pk__in=matching_pks)
    results = []
    for s in songs[:30]:
        results.append(
            {
                "id": s.pk,
                "title": s.title,
                "category": s.category.name if s.category else "",
                "original_key": s.original_key or "",
            }
        )
    return JsonResponse({"results": results})


@login_required
def tag_search_api(request):
    """JSON endpoint for tag autocomplete."""
    org = request.active_organization
    q = request.GET.get("q", "").strip()
    tags = Tag.objects.filter(organization=org).order_by("name")
    if q:
        q_norm = _normalize_accent(q)
        matching_pks = [
            t.pk for t in tags if q_norm in _normalize_accent(t.name)
        ]
        tags = tags.filter(pk__in=matching_pks)
    results = [{"id": t.pk, "name": t.name} for t in tags[:30]]
    return JsonResponse({"results": results})


@login_required
def user_search_api(request):
    """JSON endpoint for user autocomplete (member add)."""
    from django.contrib.auth.models import User

    q = request.GET.get("q", "").strip()
    org_pk = request.GET.get("org")
    users = User.objects.filter(is_active=True).order_by("username")
    if q:
        q_norm = _normalize_accent(q)
        matching_pks = [
            u.pk for u in users if q_norm in _normalize_accent(u.username) or (u.email and q_norm in _normalize_accent(u.email))
        ]
        users = users.filter(pk__in=matching_pks)
    # Exclude users already in this organization
    if org_pk:
        existing = Membership.objects.filter(organization_id=org_pk).values_list("user_id", flat=True)
        users = users.exclude(pk__in=existing)
    results = [
        {"id": u.pk, "username": u.username, "email": u.email or ""}
        for u in users[:30]
    ]
    return JsonResponse({"results": results})


# ─── Existing views ─────────────────────────────────────────────────────────────


def setlist_detail(request, setlist_id):
    setlist = get_object_or_404(SetList, id=setlist_id)
    page_size = request.GET.get("page_size", "letter")
    if page_size not in SUPPORTED_PAGE_SIZES:
        page_size = "letter"
    songs = setlist.songs.select_related("song").order_by("order")

    songs_data = []
    for s in songs:
        songs_data.append(
            {
                "obj": s,
                "plain_lyrics": strip_chords(s.song.lyrics),
            }
        )

    return render(
        request,
        "app/setlist_detail.html",
        {
            "setlist": setlist,
            "songs": songs_data,
            "page_size": page_size,
        },
    )


def setlist_export_txt(request, setlist_id):
    setlist = get_object_or_404(SetList, id=setlist_id)
    songs = setlist.songs.select_related("song").order_by("order")
    include_chords = request.GET.get("chords") == "1"

    content = f"{setlist.title}\n"
    content += f"{setlist.date}\n"
    content += "=" * 50 + "\n\n"

    for song in songs:
        content += f"{song.order}. {song.song.title} - ({song.chord})\n"
        content += "-" * 30 + "\n"

        if include_chords:
            lines = process_chordpro(
                song.song.lyrics,
                original_key=song.song.original_key,
                target_key=song.chord,
                notation=setlist.chord_notation,
            )
            for line in lines:
                chord_row = ""
                text_row = ""
                for seg in line:
                    chord_str = seg["chord"] or ""
                    text_str = seg["text"]
                    width = max(len(chord_str), len(text_str)) + 1
                    chord_row += chord_str.ljust(width)
                    text_row += text_str.ljust(width)
                chord_row = chord_row.rstrip()
                if chord_row:
                    content += chord_row + "\n"
                content += text_row.rstrip() + "\n"
        else:
            content += strip_chords(song.song.lyrics) + "\n\n"

        if song.page_break_after:
            content += "\n" + "=" * 50 + "\n\n"

    response = HttpResponse(content, content_type="text/plain; charset=utf-8")
    from urllib.parse import quote
    filename = f"{setlist.title}.txt"
    ascii_filename = filename.encode("ascii", "ignore").decode("ascii")
    response["Content-Disposition"] = (
        f'attachment; filename="{ascii_filename}"; '
        f"filename*=UTF-8''{quote(filename)}"
    )

    return response


def _build_reader_songs(entries):
    """Build reader + presentation payloads from lyric entries."""
    all_songs = []
    for i, entry in enumerate(entries):
        processed_lines = process_chordpro(
            entry.get("lyrics") or "",
            original_key=entry.get("original_key") or "",
            target_key=entry.get("target_key") or "",
            notation=entry.get("notation") or "english",
        )
        all_songs.append({
            "index": i,
            "title": entry.get("title") or "",
            "chord": entry.get("chord") or "",
            "processed_lines": processed_lines,
            "plain_lyrics": strip_chords(entry.get("lyrics") or ""),
        })

    presentation_songs = []
    for song in all_songs:
        plain_stanzas = split_lyrics_into_stanzas(song["plain_lyrics"])
        chord_stanzas = split_chord_lines_into_stanzas(song["processed_lines"])
        stanza_count = max(len(plain_stanzas), len(chord_stanzas))
        stanzas = []
        for stanza_i in range(stanza_count):
            plain_lines = (
                plain_stanzas[stanza_i] if stanza_i < len(plain_stanzas) else []
            )
            chord_lines = (
                chord_stanzas[stanza_i] if stanza_i < len(chord_stanzas) else []
            )
            if not plain_lines and not chord_lines:
                continue
            stanzas.append({
                "plain_lines": plain_lines,
                "chord_lines": chord_lines,
            })
        presentation_songs.append({
            "title": song["title"],
            "chord": song["chord"] or "",
            "song_index": song["index"],
            "stanzas": stanzas,
        })
    return all_songs, presentation_songs


def setlist_reader(request, setlist_id):
    """Public reader page — single-page with all songs for offline sharing."""
    setlist = get_object_or_404(SetList, id=setlist_id)
    songs = list(setlist.songs.select_related("song").order_by("order"))
    entries = [
        {
            "title": s.song.title,
            "chord": s.chord,
            "lyrics": s.song.lyrics,
            "original_key": s.song.original_key,
            "target_key": s.chord,
            "notation": setlist.chord_notation,
        }
        for s in songs
    ]
    all_songs, presentation_songs = _build_reader_songs(entries)
    return render(
        request,
        "app/setlist_reader.html",
        {
            "setlist": setlist,
            "total": len(all_songs),
            "all_songs": all_songs,
            "presentation_songs": presentation_songs,
            "present_on_load": request.GET.get("present") == "1",
            "reader_sw_url": reverse("setlist_reader_sw", args=[setlist.pk]),
        },
    )


@login_required
def song_reader(request, pk):
    """Presentation/reader for a single song."""
    song = get_object_or_404(Song, pk=pk, organization=request.active_organization)
    notation = request.GET.get("notation", "english")
    if notation not in ("english", "latin"):
        notation = "english"
    entries = [
        {
            "title": song.title,
            "chord": song.original_key,
            "lyrics": song.lyrics,
            "original_key": song.original_key,
            "target_key": song.original_key,
            "notation": notation,
        }
    ]
    all_songs, presentation_songs = _build_reader_songs(entries)
    reader_setlist = SimpleNamespace(title=song.title, date="", pk=song.pk)
    return render(
        request,
        "app/setlist_reader.html",
        {
            "setlist": reader_setlist,
            "total": 1,
            "all_songs": all_songs,
            "presentation_songs": presentation_songs,
            "present_on_load": request.GET.get("present") != "0",
            "reader_sw_url": reverse("song_reader_sw", args=[song.pk]),
        },
    )


def setlist_reader_sw(request, setlist_id=None, pk=None):
    """Service worker so the public reader/presentation can be reused offline."""
    script = """
const CACHE = 'songlib-present-v1';
self.addEventListener('install', event => {
  self.skipWaiting();
});
self.addEventListener('activate', event => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', event => {
  event.respondWith(
    fetch(event.request).then(response => {
      const copy = response.clone();
      caches.open(CACHE).then(cache => cache.put(event.request, copy));
      return response;
    }).catch(() => caches.match(event.request).then(cached => {
      return cached || Promise.reject(event.request);
    }))
  );
});
"""
    response = HttpResponse(script, content_type="application/javascript")
    response["Cache-Control"] = "no-cache"
    return response


class SetListSongViewSet(viewsets.ModelViewSet):
    queryset = SetListSong.objects.all()
    serializer_class = SetListSongSerializer


# ─── Organizations ──────────────────────────────────────────────────────────────


@login_required
def organization_list(request):
    memberships = Membership.objects.filter(user=request.user).select_related(
        "organization"
    )
    return render(
        request,
        "app/organization_list.html",
        {"memberships": memberships, "nav_active": "organizations"},
    )


@login_required
def organization_create(request):
    if request.method == "POST":
        form = OrganizationForm(request.POST)
        if form.is_valid():
            org = form.save(commit=False)
            org.created_by = request.user
            org.save()
            Membership.objects.create(
                user=request.user, organization=org, role="admin"
            )
            # Set as active organization
            profile, _created = UserProfile.objects.get_or_create(user=request.user)
            profile.active_organization = org
            profile.save()
            messages.success(request, _("Organization created."))
            return redirect("song_list")
    else:
        form = OrganizationForm()
    return render(
        request,
        "app/organization_form.html",
        {"form": form, "nav_active": "organizations"},
    )


@login_required
def organization_edit(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    membership = get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    if request.method == "POST":
        form = OrganizationForm(request.POST, instance=org)
        if form.is_valid():
            form.save()
            messages.success(request, _("Organization updated."))
            return redirect("organization_list")
    else:
        form = OrganizationForm(instance=org)
    return render(
        request,
        "app/organization_form.html",
        {"form": form, "organization": org, "nav_active": "organizations"},
    )


@login_required
def organization_delete(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    membership = get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    song_count = Song.objects.filter(organization=org).count()
    setlist_count = SetList.objects.filter(organization=org).count()
    if request.method == "POST":
        # If this was the active org, clear it
        profile = request.user.profile
        if profile.active_organization == org:
            # Switch to another org if available
            other = (
                Membership.objects.filter(user=request.user)
                .exclude(organization=org)
                .select_related("organization")
                .first()
            )
            profile.active_organization = other.organization if other else None
            profile.save()
        org.delete()
        messages.success(request, _("Organization deleted."))
        return redirect("organization_list")
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": org,
            "object_name": org.name,
            "cancel_url": "organization_list",
            "warning": _("This will delete %(songs)d song(s) and %(setlists)d set list(s).")
            % {"songs": song_count, "setlists": setlist_count}
            if song_count or setlist_count
            else None,
            "nav_active": "organizations",
        },
    )


@login_required
def organization_switch(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    get_object_or_404(Membership, user=request.user, organization=org)
    profile, _created = UserProfile.objects.get_or_create(user=request.user)
    profile.active_organization = org
    profile.save()
    messages.success(
        request, _("Switched to %(org)s.") % {"org": org.name}
    )
    return redirect("song_list")


@login_required
def organization_members(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    user_membership = get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    memberships = Membership.objects.filter(organization=org).select_related("user")
    form = MemberAddForm()
    return render(
        request,
        "app/organization_members.html",
        {
            "organization": org,
            "memberships": memberships,
            "form": form,
            "nav_active": "organizations",
        },
    )


@login_required
@require_POST
def organization_add_member(request, pk):
    org = get_object_or_404(Organization, pk=pk)
    get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    form = MemberAddForm(request.POST)
    if form.is_valid():
        from django.contrib.auth.models import User

        username = form.cleaned_data["username"]
        role = form.cleaned_data["role"]
        try:
            user = User.objects.get(username=username)
        except User.DoesNotExist:
            messages.error(request, _("User '%(username)s' not found.") % {"username": username})
            return redirect("organization_members", pk=pk)
        membership, created = Membership.objects.get_or_create(
            user=user,
            organization=org,
            defaults={"role": role},
        )
        if created:
            messages.success(
                request,
                _("%(username)s added to the organization.") % {"username": username},
            )
        else:
            messages.warning(
                request,
                _("%(username)s is already a member.") % {"username": username},
            )
    return redirect("organization_members", pk=pk)


@login_required
@require_POST
def organization_remove_member(request, pk, user_id):
    org = get_object_or_404(Organization, pk=pk)
    get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    membership = get_object_or_404(Membership, organization=org, user_id=user_id)
    if membership.user == request.user:
        # Cannot remove yourself if you're the only admin
        admin_count = Membership.objects.filter(
            organization=org, role="admin"
        ).count()
        if admin_count <= 1:
            messages.error(request, _("Cannot remove the only admin."))
            return redirect("organization_members", pk=pk)
    membership.delete()
    messages.success(request, _("Member removed."))
    return redirect("organization_members", pk=pk)


@login_required
@require_POST
def organization_change_role(request, pk, user_id):
    org = get_object_or_404(Organization, pk=pk)
    get_object_or_404(
        Membership, user=request.user, organization=org, role="admin"
    )
    membership = get_object_or_404(Membership, organization=org, user_id=user_id)
    if membership.role == "admin":
        # Prevent removing last admin
        admin_count = Membership.objects.filter(
            organization=org, role="admin"
        ).count()
        if admin_count <= 1:
            messages.error(request, _("Cannot demote the only admin."))
            return redirect("organization_members", pk=pk)
        membership.role = "member"
    else:
        membership.role = "admin"
    membership.save()
    messages.success(
        request,
        _("%(username)s is now %(role)s.")
        % {"username": membership.user.username, "role": membership.get_role_display()},
    )
    return redirect("organization_members", pk=pk)


# ─── Recordings ─────────────────────────────────────────────────────────────────


def _track(recording, src=None, download=None):
    """Payload the audio player needs for one recording."""
    r = recording
    if src is None:
        src = reverse("recording_stream", args=[r.pk])
        download = f"{src}?download=1"
    context = []
    if r.song_id and r.song:
        context.append(r.song.title)
    if r.setlist_id and r.setlist:
        context.append(r.setlist.title)
    return {
        "id": r.pk,
        "title": r.title,
        "label": str(r.label),
        "tone": r.tone,
        "context": " · ".join(context),
        "src": src,
        "download": download,
        "duration": r.duration,
        "peaks": r.peaks or [],
    }


def _active_share(**target):
    return ShareLink.objects.filter(is_active=True, **target).first()


def _upload_config(song=None, setlist=None):
    """Everything the uploader widget needs, serialised with json_script."""
    config = {
        "uploadUrl": reverse("recording_upload"),
        "maxBytes": max_upload_bytes(),
        "song": song.pk if song else None,
        "setlist": setlist.pk if setlist else None,
        "defaultKind": "live" if setlist else "reference",
        "defaultDate": (setlist.date if setlist else timezone.localdate()).isoformat(),
        "kinds": [{"value": k, "label": str(v)} for k, v in RECORDING_KIND_CHOICES],
        "voices": [{"value": k, "label": str(v)} for k, v in VOICE_PART_CHOICES],
        "songs": [],
    }
    if setlist:
        seen = set()
        for sls in setlist.songs.select_related("song").order_by("order"):
            if sls.song_id in seen:
                continue
            seen.add(sls.song_id)
            config["songs"].append({"value": sls.song_id, "label": sls.song.title})
    return config


def _recording_home(recording):
    if recording.setlist_id:
        return reverse("setlist_edit", args=[recording.setlist_id]) + "?tab=recordings"
    if recording.song_id:
        return reverse("song_detail", args=[recording.song_id])
    return reverse("recording_list")


def _safe_next(request, default):
    candidate = request.POST.get("next") or request.GET.get("next")
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return default


def _json_body(request):
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _clean_peaks(raw):
    if not isinstance(raw, list):
        return []
    peaks = []
    for value in raw[:2000]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number != number:  # NaN
            continue
        peaks.append(round(min(1.0, max(0.0, number)), 3))
    return peaks


def _clean_duration(raw):
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0 or value > 24 * 3600:
        return None
    return round(value, 2)


def _stream_response(request, recording, download=False):
    download_name = recording.download_name if download else None
    if is_s3(recording.file.storage):
        response = redirect(presigned_get(recording.file, download_name=download_name))
        response["Cache-Control"] = "private, max-age=300"
        return response
    return ranged_file_response(
        request, recording.file, recording.content_type, download_name=download_name
    )


@login_required
def recording_list(request):
    org = request.active_organization
    base = Recording.objects.ready().filter(organization=org)
    qs = base.select_related("song", "setlist")
    kind = request.GET.get("kind", "")
    if kind not in dict(RECORDING_KIND_CHOICES):
        kind = ""
    if kind:
        qs = qs.filter(kind=kind)
    voice = request.GET.get("voice", "")
    if voice not in dict(VOICE_PART_CHOICES):
        voice = ""
    if voice:
        qs = qs.filter(voice_part=voice)
    q = request.GET.get("q", "").strip()
    if q:
        q_norm = _normalize_accent(q)
        matching = [
            r.pk
            for r in qs
            if q_norm in _normalize_accent(r.title)
            or (r.song and q_norm in _normalize_accent(r.song.title))
            or (r.setlist and q_norm in _normalize_accent(r.setlist.title))
        ]
        qs = qs.filter(pk__in=matching)
    paginator = Paginator(qs.order_by("-created_at"), 40)
    page_obj = paginator.get_page(request.GET.get("page"))

    kind_counts = dict(base.values_list("kind").annotate(n=Count("id")))
    stats = base.aggregate(total=Count("id"), seconds=Sum("duration"))
    shows = (
        SetList.objects.filter(organization=org, recordings__status="ready")
        .annotate(
            rec_count=Count("recordings", filter=Q(recordings__status="ready"), distinct=True),
            seconds=Sum("recordings__duration", filter=Q(recordings__status="ready")),
        )
        .order_by("-date")[:6]
    )
    recordings = list(page_obj.object_list)
    return render(
        request,
        "app/recording_list.html",
        {
            "page_obj": page_obj,
            "recordings": recordings,
            "tracks": [_track(r) for r in recordings],
            "kind": kind,
            "voice": voice,
            "q": q,
            "kinds": [
                {"value": k, "label": v, "count": kind_counts.get(k, 0)}
                for k, v in RECORDING_KIND_CHOICES
            ],
            "voices": VOICE_PART_CHOICES,
            "total": stats["total"] or 0,
            "total_minutes": round((stats["seconds"] or 0) / 60),
            "song_total": base.exclude(song=None).values("song").distinct().count(),
            "show_total": base.exclude(setlist=None).values("setlist").distinct().count(),
            "shows": shows,
            "nav_active": "recordings",
        },
    )


@login_required
@require_POST
def recording_upload(request):
    """Register an upload and return instructions to send the file to storage."""
    org = request.active_organization
    data = _json_body(request)
    if data is None:
        return JsonResponse({"error": _("Invalid request.")}, status=400)

    filename = str(data.get("filename") or "")[:255]
    normalized = normalize_audio_type(filename, data.get("content_type"))
    if not normalized:
        return JsonResponse({"error": _("Only audio files can be uploaded.")}, status=400)
    content_type, ext = normalized
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    limit = max_upload_bytes()
    if size <= 0:
        return JsonResponse({"error": _("The file is empty.")}, status=400)
    if size > limit:
        return JsonResponse(
            {
                "error": _("The file is too large (maximum %(mb)d MB).")
                % {"mb": limit // (1024 * 1024)}
            },
            status=400,
        )

    setlist = None
    if data.get("setlist"):
        setlist = get_object_or_404(SetList, pk=data.get("setlist"), organization=org)
    form = RecordingForm(data, organization=org, setlist=setlist)
    if not form.is_valid():
        errors = {field: [str(e) for e in errs] for field, errs in form.errors.items()}
        first = next(iter(errors.values()))[0] if errors else _("Invalid data.")
        return JsonResponse({"error": first, "errors": errors}, status=400)

    recording = form.save(commit=False)
    recording.organization = org
    recording.setlist = setlist
    recording.uploaded_by = request.user
    recording.original_filename = filename
    recording.content_type = content_type
    recording.size = size
    recording.status = "pending"
    if not recording.title:
        stem = filename.rsplit(".", 1)[0].strip() if filename else ""
        recording.title = (stem or (recording.song.title if recording.song else ""))[:200] or str(
            _("Recording")
        )
    if not recording.recorded_at:
        recording.recorded_at = setlist.date if setlist else timezone.localdate()
    recording.file.name = recording.file.field.generate_filename(recording, f"audio{ext}")
    recording.save()

    if is_s3(recording.file.storage):
        upload = {"method": "s3", **presigned_post(recording.file.name, content_type, limit)}
    else:
        upload = {
            "method": "local",
            "url": reverse("recording_upload_local", args=[recording.pk]),
            "fields": {},
        }
    return JsonResponse(
        {
            "id": recording.pk,
            "upload": upload,
            "complete_url": reverse("recording_complete", args=[recording.pk]),
        }
    )


@login_required
@require_POST
def recording_upload_local(request, pk):
    """Receive the file when storage is the local filesystem (development)."""
    recording = get_object_or_404(
        Recording, pk=pk, organization=request.active_organization, status="pending"
    )
    if is_s3(recording.file.storage):
        return JsonResponse({"error": _("Upload directly to storage.")}, status=400)
    upload = request.FILES.get("file")
    if not upload:
        return JsonResponse({"error": _("No file received.")}, status=400)
    if upload.size > max_upload_bytes():
        return JsonResponse({"error": _("The file is too large.")}, status=400)
    storage = recording.file.storage
    saved = storage.save(recording.file.name, upload)
    if saved != recording.file.name:
        recording.file.name = saved
        recording.save(update_fields=["file"])
    return JsonResponse({"ok": True})


@login_required
@require_POST
def recording_complete(request, pk):
    """Confirm the upload reached storage and store waveform/duration."""
    recording = get_object_or_404(Recording, pk=pk, organization=request.active_organization)
    data = _json_body(request) or {}
    if recording.status == "pending":
        storage = recording.file.storage
        if not recording.file.name or not storage.exists(recording.file.name):
            return JsonResponse({"error": _("The file did not reach storage.")}, status=400)
        size = storage.size(recording.file.name)
        if size > max_upload_bytes():
            recording.delete()
            return JsonResponse({"error": _("The file is too large.")}, status=400)
        recording.size = size
        recording.status = "ready"
    duration = _clean_duration(data.get("duration"))
    if duration:
        recording.duration = duration
    peaks = _clean_peaks(data.get("peaks"))
    if peaks:
        recording.peaks = peaks
    recording.save()
    return JsonResponse({"ok": True, "id": recording.pk, "track": _track(recording)})


@login_required
def recording_stream(request, pk):
    recording = get_object_or_404(
        Recording, pk=pk, organization=request.active_organization, status="ready"
    )
    return _stream_response(request, recording, download=request.GET.get("download") == "1")


@login_required
def recording_edit(request, pk):
    org = request.active_organization
    recording = get_object_or_404(
        Recording.objects.select_related("song", "setlist"),
        pk=pk,
        organization=org,
        status="ready",
    )
    next_url = _safe_next(request, _recording_home(recording))
    if request.method == "POST":
        form = RecordingForm(request.POST, instance=recording, organization=org)
        if form.is_valid():
            form.save()
            messages.success(request, _("Recording updated."))
            return redirect(next_url)
    else:
        form = RecordingForm(instance=recording, organization=org)
    return render(
        request,
        "app/recording_form.html",
        {
            "form": form,
            "recording": recording,
            "tracks": [_track(recording)],
            "next_url": next_url,
            "nav_active": "recordings",
        },
    )


@login_required
def recording_delete(request, pk):
    recording = get_object_or_404(
        Recording, pk=pk, organization=request.active_organization
    )
    next_url = _safe_next(request, _recording_home(recording))
    if request.method == "POST":
        recording.delete()
        messages.success(request, _("Recording deleted."))
        return redirect(next_url)
    return render(
        request,
        "app/confirm_delete.html",
        {
            "object": recording,
            "object_name": recording.title,
            "cancel_href": next_url,
            "next_url": next_url,
            "warning": _("The audio file will be permanently deleted."),
            "nav_active": "recordings",
        },
    )


# ─── Share links ────────────────────────────────────────────────────────────────


def _share_payload(request, link):
    return {
        "token": link.token,
        "url": request.build_absolute_uri(reverse("share_detail", args=[link.token])),
        "revoke_url": reverse("sharelink_revoke", args=[link.token]),
        "title": str(link.target),
    }


@login_required
@require_POST
def sharelink_create(request):
    org = request.active_organization
    target = request.POST.get("target")
    pk = request.POST.get("id")
    if target == "recording":
        lookup = {"recording": get_object_or_404(Recording, pk=pk, organization=org, status="ready")}
    elif target == "song":
        lookup = {"song": get_object_or_404(Song, pk=pk, organization=org)}
    elif target == "setlist":
        lookup = {"setlist": get_object_or_404(SetList, pk=pk, organization=org)}
    else:
        return JsonResponse({"error": _("Invalid request.")}, status=400)
    link = ShareLink.objects.filter(organization=org, is_active=True, **lookup).first()
    if link is None:
        link = ShareLink.objects.create(organization=org, created_by=request.user, **lookup)
    return JsonResponse(_share_payload(request, link))


@login_required
@require_POST
def sharelink_revoke(request, token):
    link = get_object_or_404(ShareLink, token=token, organization=request.active_organization)
    link.is_active = False
    link.save(update_fields=["is_active"])
    return JsonResponse({"ok": True})


def share_detail(request, token):
    """Public page behind a secret link: listen (and download) shared recordings."""
    link = get_object_or_404(
        ShareLink.objects.select_related("organization", "recording", "song", "setlist"),
        token=token,
        is_active=True,
    )
    recordings = link.recordings()
    tracks = []
    for r in recordings:
        src = reverse("share_stream", args=[token, r.pk])
        tracks.append(_track(r, src=src, download=f"{src}?download=1" if link.allow_download else None))
    lyrics_song = link.song or (link.recording.song if link.recording_id else None)
    total_seconds = sum(r.duration or 0 for r in recordings)
    response = render(
        request,
        "app/share_detail.html",
        {
            "link": link,
            "target": link.target,
            "target_type": link.target_type,
            "organization": link.organization,
            "recordings": recordings,
            "tracks": tracks,
            "lyrics": strip_chords(lyrics_song.lyrics) if lyrics_song else "",
            "lyrics_song": lyrics_song,
            "total_minutes": round(total_seconds / 60),
        },
    )
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "no-referrer"
    return response


def share_stream(request, token, rec_pk):
    link = get_object_or_404(ShareLink, token=token, is_active=True)
    recording = get_object_or_404(link.recording_queryset(), pk=rec_pk)
    download = request.GET.get("download") == "1" and link.allow_download
    return _stream_response(request, recording, download=download)
