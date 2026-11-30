from django.test import TestCase

from app.chords import (
    split_chord_lines_into_slides,
    split_lyrics_into_slides,
    split_lyrics_into_stanzas,
)


class SplitLyricsIntoSlidesTests(TestCase):
    def test_empty_text(self):
        self.assertEqual(split_lyrics_into_slides(""), [])
        self.assertEqual(split_lyrics_into_slides("   \n  "), [])

    def test_stanza_breaks(self):
        text = "Line one\nLine two\n\nLine three"
        self.assertEqual(
            split_lyrics_into_stanzas(text),
            [["Line one", "Line two"], ["Line three"]],
        )
        self.assertEqual(
            split_lyrics_into_slides(text),
            [["Line one", "Line two"], ["Line three"]],
        )

    def test_long_stanza_stays_together_by_default(self):
        text = "A\nB\nC\nD\nE"
        self.assertEqual(
            split_lyrics_into_slides(text),
            [["A", "B", "C", "D", "E"]],
        )

    def test_long_stanza_splits_at_max_lines(self):
        text = "A\nB\nC\nD\nE"
        self.assertEqual(
            split_lyrics_into_slides(text, max_lines=4),
            [["A", "B", "C", "D"], ["E"]],
        )

    def test_chord_lines_follow_same_structure(self):
        plain = "Verse one\n\nChorus line"
        chord_lines = [
            [{"chord": "C", "text": "Verse one"}],
            [{"chord": None, "text": ""}],
            [{"chord": "G", "text": "Chorus line"}],
        ]
        plain_slides = split_lyrics_into_slides(plain)
        chord_slides = split_chord_lines_into_slides(chord_lines)
        self.assertEqual(len(plain_slides), len(chord_slides))
        self.assertEqual(len(plain_slides[0]), len(chord_slides[0]))


# ─── Recordings ─────────────────────────────────────────────────────────────────

import json  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
from datetime import date  # noqa: E402
from unittest import mock  # noqa: E402

from django.contrib.auth.models import User  # noqa: E402
from django.core.files.base import ContentFile  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.urls import reverse  # noqa: E402

from app.models import (  # noqa: E402
    Category,
    Membership,
    Organization,
    Recording,
    SetList,
    SetListSong,
    ShareLink,
    Song,
    order_setlist_recordings,
)
from app.storage import normalize_audio_type  # noqa: E402

TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix="songlib-test-media-")
LOCAL_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(
    STORAGES=LOCAL_STORAGES,
    MEDIA_ROOT=TEST_MEDIA_ROOT,
    RECORDINGS_MAX_UPLOAD_MB=1,
)
class RecordingTestBase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.user = User.objects.create_user("ana", password="pw")
        self.org = self._org_for(self.user, "Coro")
        self.category = Category.objects.create(name="Himnos", organization=self.org)
        self.song = Song.objects.create(
            title="Santo",
            category=self.category,
            lyrics="[C]Santo, [G]santo",
            original_key="C",
            organization=self.org,
        )
        self.other_song = Song.objects.create(
            title="Aleluya",
            category=self.category,
            lyrics="Aleluya",
            organization=self.org,
        )
        self.setlist = SetList.objects.create(
            title="Domingo", date=date(2026, 11, 29), organization=self.org
        )
        SetListSong.objects.create(setlist=self.setlist, song=self.song, order=1, chord="C")
        self.client.force_login(self.user)

    def _org_for(self, user, name):
        org = Organization.objects.create(name=name, created_by=user)
        Membership.objects.create(user=user, organization=org, role="admin")
        profile = user.profile
        profile.active_organization = org
        profile.save()
        return org

    def make_recording(self, **kwargs):
        data = {
            "organization": self.org,
            "song": self.song,
            "title": "Referencia",
            "kind": "reference",
            "status": "ready",
            "content_type": "audio/mpeg",
            "duration": 62.0,
        }
        data.update(kwargs)
        recording = Recording(**data)
        recording.file.save("audio.mp3", ContentFile(b"ID3" + b"\0" * 100), save=False)
        recording.save()
        return recording

    def post_json(self, url, body):
        return self.client.post(url, json.dumps(body), content_type="application/json")


class NormalizeAudioTypeTests(TestCase):
    def test_accepts_audio_types_and_strips_codecs(self):
        self.assertEqual(normalize_audio_type("a.mp3", "audio/mpeg"), ("audio/mpeg", ".mp3"))
        self.assertEqual(
            normalize_audio_type("take.webm", "audio/webm;codecs=opus"), ("audio/webm", ".webm")
        )

    def test_falls_back_to_extension_for_generic_types(self):
        self.assertEqual(normalize_audio_type("song.m4a", "video/mp4"), ("audio/mp4", ".m4a"))
        self.assertEqual(normalize_audio_type("song.flac", ""), ("audio/flac", ".flac"))

    def test_rejects_non_audio(self):
        self.assertIsNone(normalize_audio_type("doc.pdf", "application/pdf"))
        self.assertIsNone(normalize_audio_type("clip.mp4", "video/mp4"))


class RecordingUploadTests(RecordingTestBase):
    def test_local_upload_flow(self):
        response = self.post_json(
            reverse("recording_upload"),
            {
                "filename": "guia_tenor.mp3",
                "content_type": "audio/mpeg",
                "size": 200,
                "song": self.song.pk,
                "kind": "voice_guide",
                "voice_part": "tenor",
                "title": "",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["upload"]["method"], "local")
        recording = Recording.objects.get(pk=data["id"])
        self.assertEqual(recording.status, "pending")
        self.assertEqual(recording.title, "guia_tenor")
        self.assertEqual(recording.voice_part, "tenor")
        self.assertEqual(recording.uploaded_by, self.user)
        self.assertTrue(recording.file.name.startswith(f"orgs/{self.org.pk}/recordings/"))
        self.assertTrue(recording.file.name.endswith(".mp3"))

        upload = SimpleUploadedFile("guia_tenor.mp3", b"\xff" * 200, content_type="audio/mpeg")
        response = self.client.post(data["upload"]["url"], {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)

        response = self.post_json(
            data["complete_url"],
            {"duration": 12.5, "peaks": [0.5, 2, -1, "x", 0.25, float("nan")]},
        )
        self.assertEqual(response.status_code, 200, response.content)
        recording.refresh_from_db()
        self.assertEqual(recording.status, "ready")
        self.assertEqual(recording.size, 200)
        self.assertEqual(recording.duration, 12.5)
        self.assertEqual(recording.peaks, [0.5, 1.0, 0.0, 0.25])
        self.assertTrue(recording.file.storage.exists(recording.file.name))

    def test_rejects_non_audio(self):
        response = self.post_json(
            reverse("recording_upload"),
            {"filename": "x.pdf", "content_type": "application/pdf", "size": 10, "song": self.song.pk},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Recording.objects.exists())

    def test_rejects_files_over_the_limit(self):
        response = self.post_json(
            reverse("recording_upload"),
            {
                "filename": "show.wav",
                "content_type": "audio/wav",
                "size": 2 * 1024 * 1024,
                "song": self.song.pk,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Recording.objects.exists())

    def test_song_recording_requires_song(self):
        response = self.post_json(
            reverse("recording_upload"),
            {"filename": "a.mp3", "content_type": "audio/mpeg", "size": 10},
        )
        self.assertEqual(response.status_code, 400)

    def test_setlist_upload_defaults_and_song_must_be_in_setlist(self):
        response = self.post_json(
            reverse("recording_upload"),
            {
                "filename": "show.mp3",
                "content_type": "audio/mpeg",
                "size": 10,
                "setlist": self.setlist.pk,
                "song": self.other_song.pk,
                "kind": "live",
            },
        )
        self.assertEqual(response.status_code, 400)

        response = self.post_json(
            reverse("recording_upload"),
            {
                "filename": "show.mp3",
                "content_type": "audio/mpeg",
                "size": 10,
                "setlist": self.setlist.pk,
                "kind": "live",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        recording = Recording.objects.get(pk=response.json()["id"])
        self.assertEqual(recording.setlist, self.setlist)
        self.assertIsNone(recording.song)
        self.assertEqual(recording.recorded_at, self.setlist.date)

    def test_complete_requires_file_in_storage(self):
        recording = Recording.objects.create(
            organization=self.org,
            song=self.song,
            title="Pendiente",
            status="pending",
            file=f"orgs/{self.org.pk}/recordings/missing.mp3",
        )
        response = self.post_json(reverse("recording_complete", args=[recording.pk]), {})
        self.assertEqual(response.status_code, 400)
        recording.refresh_from_db()
        self.assertEqual(recording.status, "pending")


class RecordingAccessTests(RecordingTestBase):
    def test_other_organization_gets_404(self):
        recording = self.make_recording()
        stranger = User.objects.create_user("bob", password="pw")
        self._org_for(stranger, "Banda")
        self.client.force_login(stranger)
        for name in ("recording_stream", "recording_edit", "recording_delete"):
            self.assertEqual(
                self.client.get(reverse(name, args=[recording.pk])).status_code, 404, name
            )
        self.assertEqual(
            self.post_json(reverse("recording_complete", args=[recording.pk]), {}).status_code,
            404,
        )
        response = self.client.post(
            reverse("sharelink_create"), {"target": "recording", "id": recording.pk}
        )
        self.assertEqual(response.status_code, 404)

    def test_local_stream_supports_range(self):
        recording = self.make_recording()
        response = self.client.get(
            reverse("recording_stream", args=[recording.pk]), HTTP_RANGE="bytes=0-9"
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 0-9/103")
        self.assertEqual(b"".join(response.streaming_content), b"ID3" + b"\0" * 7)

    def test_download_sets_attachment(self):
        recording = self.make_recording(title="Mi Guía")
        response = self.client.get(reverse("recording_stream", args=[recording.pk]) + "?download=1")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("mi-guia.mp3", response["Content-Disposition"])

    def test_s3_stream_redirects_to_presigned_url(self):
        recording = self.make_recording()
        with mock.patch("app.views.is_s3", return_value=True), mock.patch(
            "app.views.presigned_get", return_value="https://bucket.s3.amazonaws.com/signed"
        ):
            response = self.client.get(reverse("recording_stream", args=[recording.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://bucket.s3.amazonaws.com/signed")

    def test_edit_recording(self):
        recording = self.make_recording()
        next_url = reverse("song_detail", args=[self.song.pk])
        response = self.client.post(
            reverse("recording_edit", args=[recording.pk]),
            {
                "title": "Guía soprano",
                "kind": "voice_guide",
                "voice_part": "soprano",
                "song": self.song.pk,
                "recorded_at": "2026-11-01",
                "notes": "Lento",
                "next": next_url,
            },
        )
        self.assertRedirects(response, next_url)
        recording.refresh_from_db()
        self.assertEqual(recording.label, "Soprano")
        self.assertEqual(recording.notes, "Lento")

    def test_edit_clears_voice_part_for_other_types(self):
        recording = self.make_recording(kind="voice_guide", voice_part="alto")
        self.client.post(
            reverse("recording_edit", args=[recording.pk]),
            {"title": "Ref", "kind": "reference", "voice_part": "alto", "song": self.song.pk},
        )
        recording.refresh_from_db()
        self.assertEqual(recording.voice_part, "")


class RecordingDeletionTests(RecordingTestBase):
    def test_deleting_recording_removes_file(self):
        recording = self.make_recording()
        storage, name = recording.file.storage, recording.file.name
        self.assertTrue(storage.exists(name))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("recording_delete", args=[recording.pk]))
        self.assertFalse(Recording.objects.filter(pk=recording.pk).exists())
        self.assertFalse(storage.exists(name))

    def test_deleting_song_keeps_show_recordings(self):
        reference = self.make_recording()
        live = self.make_recording(setlist=self.setlist, kind="live", title="En vivo")
        with self.captureOnCommitCallbacks(execute=True):
            self.song.delete()
        self.assertFalse(Recording.objects.filter(pk=reference.pk).exists())
        live.refresh_from_db()
        self.assertIsNone(live.song)
        self.assertEqual(live.setlist, self.setlist)


class ShareLinkTests(RecordingTestBase):
    def test_setlist_share_is_public_and_scoped(self):
        show = self.make_recording(setlist=self.setlist, kind="live", title="Show completo", song=None)
        live = self.make_recording(setlist=self.setlist, kind="live", title="Santo en vivo")
        reference = self.make_recording(title="Solo referencia")

        response = self.client.post(
            reverse("sharelink_create"), {"target": "setlist", "id": self.setlist.pk}
        )
        self.assertEqual(response.status_code, 200)
        token = response.json()["token"]
        self.assertIn(f"/share/{token}/", response.json()["url"])

        self.client.logout()
        page = self.client.get(reverse("share_detail", args=[token]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Show completo")
        self.assertContains(page, "Santo en vivo")
        self.assertNotContains(page, "Solo referencia")
        self.assertEqual(page["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(
            [r.pk for r in page.context["recordings"]], [show.pk, live.pk]
        )

        ok = self.client.get(reverse("share_stream", args=[token, live.pk]))
        self.assertEqual(ok.status_code, 200)
        blocked = self.client.get(reverse("share_stream", args=[token, reference.pk]))
        self.assertEqual(blocked.status_code, 404)

    def test_create_reuses_active_link(self):
        recording = self.make_recording()
        first = self.client.post(
            reverse("sharelink_create"), {"target": "recording", "id": recording.pk}
        ).json()
        second = self.client.post(
            reverse("sharelink_create"), {"target": "recording", "id": recording.pk}
        ).json()
        self.assertEqual(first["token"], second["token"])
        self.assertEqual(ShareLink.objects.count(), 1)

    def test_revoked_link_is_gone(self):
        recording = self.make_recording()
        link = ShareLink.objects.create(organization=self.org, song=self.song)
        response = self.client.post(reverse("sharelink_revoke", args=[link.token]))
        self.assertEqual(response.status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("share_detail", args=[link.token])).status_code, 404)
        self.assertEqual(
            self.client.get(reverse("share_stream", args=[link.token, recording.pk])).status_code,
            404,
        )

    def test_no_download_when_disabled(self):
        recording = self.make_recording()
        link = ShareLink.objects.create(organization=self.org, recording=recording, allow_download=False)
        self.client.logout()
        response = self.client.get(
            reverse("share_stream", args=[link.token, recording.pk]) + "?download=1"
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("attachment", response.get("Content-Disposition", ""))


class RecordingPagesTests(RecordingTestBase):
    def test_pages_render(self):
        self.make_recording(kind="voice_guide", voice_part="bass", peaks=[0.1, 0.9, 0.4])
        self.make_recording(setlist=self.setlist, kind="live", title="En vivo")
        urls = [
            reverse("song_detail", args=[self.song.pk]),
            reverse("song_detail", args=[self.song.pk]) + "?notation=latin",
            reverse("setlist_edit", args=[self.setlist.pk]) + "?tab=recordings",
            reverse("recording_list"),
            reverse("recording_list") + "?kind=voice_guide&voice=bass&q=santo",
            reverse("song_list"),
            reverse("setlist_list"),
        ]
        for url in urls:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)
        detail = self.client.get(reverse("song_detail", args=[self.song.pk]))
        self.assertContains(detail, 'id="songTracks"')
        self.assertContains(detail, "uploadConfig")

    def test_setlist_recordings_order(self):
        song_b = self.other_song
        SetListSong.objects.create(setlist=self.setlist, song=song_b, order=0, chord="D")
        late = self.make_recording(setlist=self.setlist, kind="live", song=self.song)
        early = self.make_recording(setlist=self.setlist, kind="live", song=song_b)
        full = self.make_recording(setlist=self.setlist, kind="live", song=None)
        ordered = order_setlist_recordings(
            self.setlist, Recording.objects.filter(setlist=self.setlist)
        )
        self.assertEqual([r.pk for r in ordered], [full.pk, early.pk, late.pk])

    def test_mini_bars(self):
        recording = self.make_recording(peaks=[0, 0.5, 1] * 100)
        bars = recording.mini_bars
        self.assertEqual(len(bars), 40)
        self.assertTrue(all(8 <= b <= 100 for b in bars))
        self.assertEqual(self.make_recording(peaks=[]).mini_bars, [])
