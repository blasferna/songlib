import os
import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _


def _share_token():
    return secrets.token_urlsafe(18)


NOTATION_CHOICES = [
    ("english", _("English (C, D, E…)")),
    ("latin", _("Latin (Do, Re, Mi…)")),
]

ROLE_CHOICES = [
    ("admin", _("Admin")),
    ("member", _("Member")),
]


class Organization(models.Model):
    name = models.CharField(_("name"), max_length=200)
    slug = models.SlugField(_("slug"), max_length=200, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_organizations",
        verbose_name=_("created by"),
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name)
            slug = base_slug
            n = 1
            while Organization.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug = f"{base_slug}-{n}"
                n += 1
            self.slug = slug
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = _("Organization")
        verbose_name_plural = _("Organizations")
        ordering = ["name"]


class Membership(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("user"),
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name=_("organization"),
    )
    role = models.CharField(
        _("role"), max_length=20, choices=ROLE_CHOICES, default="member"
    )
    created_at = models.DateTimeField(_("joined at"), auto_now_add=True)

    class Meta:
        verbose_name = _("Membership")
        verbose_name_plural = _("Memberships")
        unique_together = ("user", "organization")

    def __str__(self):
        return f"{self.user} — {self.organization} ({self.get_role_display()})"

    @property
    def is_admin(self):
        return self.role == "admin"


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
        verbose_name=_("user"),
    )
    active_organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("active organization"),
    )

    class Meta:
        verbose_name = _("User profile")
        verbose_name_plural = _("User profiles")

    def __str__(self):
        return f"{self.user} profile"


class Category(models.Model):
    name = models.CharField(_("name"), max_length=200)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, verbose_name=_("organization")
    )

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = _("Category")
        verbose_name_plural = _("Categories")
        unique_together = ("name", "organization")


class Tag(models.Model):
    name = models.CharField(_("name"), max_length=200)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, verbose_name=_("organization")
    )

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = _("Tag")
        verbose_name_plural = _("Tags")
        unique_together = ("name", "organization")


class Song(models.Model):
    title = models.CharField(_("title"), max_length=200)
    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, verbose_name=_("category")
    )
    lyrics = models.TextField(
        _("lyrics"),
        help_text=_("Use ChordPro format: [Am]word [G]word. Chords are optional."),
    )
    original_key = models.CharField(
        _("original key"), max_length=10, blank=True, default=""
    )
    tags = models.ManyToManyField(Tag, blank=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, verbose_name=_("organization")
    )

    def __str__(self):
        return self.title

    class Meta:
        verbose_name = _("Song")
        verbose_name_plural = _("Songs")


class SetList(models.Model):
    title = models.CharField(_("title"), max_length=200)
    date = models.DateField(_("date"))
    chord_notation = models.CharField(
        _("chord notation"),
        max_length=10,
        choices=NOTATION_CHOICES,
        default="english",
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, verbose_name=_("organization")
    )

    def __str__(self):
        return self.title

    class Meta:
        verbose_name = _("Set list")
        verbose_name_plural = _("Set lists")


class SetListSong(models.Model):
    setlist = models.ForeignKey(
        SetList, related_name="songs", on_delete=models.CASCADE, verbose_name="set list"
    )
    order = models.PositiveIntegerField(_("order"))
    song = models.ForeignKey(Song, on_delete=models.CASCADE, verbose_name=_("song"))
    chord = models.CharField(max_length=20, verbose_name=_("chord"))
    font_size = models.PositiveIntegerField(_("font size"), default=14)
    page_break_after = models.BooleanField(_("page break"), default=False)

    class Meta:
        ordering = ["order"]
        verbose_name = _("Set list song")
        verbose_name_plural = _("Set list songs")

    def __str__(self):
        return f"{self.order} - {self.song}"


RECORDING_KIND_CHOICES = [
    ("reference", _("Reference")),
    ("voice_guide", _("Voice guide")),
    ("rehearsal", _("Rehearsal")),
    ("live", _("Live")),
]

VOICE_PART_CHOICES = [
    ("soprano", _("Soprano")),
    ("alto", _("Alto")),
    ("tenor", _("Tenor")),
    ("bass", _("Bass")),
    ("lead", _("Lead vocal")),
    ("instrument", _("Instrument")),
]

RECORDING_STATUS_CHOICES = [
    ("pending", _("Uploading")),
    ("ready", _("Ready")),
]


def recording_upload_to(instance, filename):
    """Storage key for a recording: orgs/<org>/recordings/<uuid><ext>."""
    ext = os.path.splitext(filename)[1].lower()
    return f"orgs/{instance.organization_id}/recordings/{uuid.uuid4().hex}{ext}"


class RecordingQuerySet(models.QuerySet):
    def ready(self):
        return self.filter(status="ready")


class Recording(models.Model):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="recordings",
        verbose_name=_("organization"),
    )
    song = models.ForeignKey(
        Song,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recordings",
        verbose_name=_("song"),
    )
    setlist = models.ForeignKey(
        SetList,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="recordings",
        verbose_name=_("set list"),
    )
    title = models.CharField(_("title"), max_length=200)
    kind = models.CharField(
        _("type"), max_length=20, choices=RECORDING_KIND_CHOICES, default="reference"
    )
    voice_part = models.CharField(
        _("voice part"), max_length=20, choices=VOICE_PART_CHOICES, blank=True, default=""
    )
    notes = models.TextField(_("notes"), blank=True, default="")
    recorded_at = models.DateField(_("recorded on"), null=True, blank=True)
    file = models.FileField(_("file"), upload_to=recording_upload_to, max_length=500)
    original_filename = models.CharField(
        _("original file name"), max_length=255, blank=True, default=""
    )
    content_type = models.CharField(_("content type"), max_length=100, blank=True, default="")
    size = models.PositiveBigIntegerField(_("size"), null=True, blank=True)
    duration = models.FloatField(_("duration"), null=True, blank=True)
    peaks = models.JSONField(_("waveform"), default=list, blank=True)
    status = models.CharField(
        _("status"), max_length=10, choices=RECORDING_STATUS_CHOICES, default="pending"
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recordings",
        verbose_name=_("uploaded by"),
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    objects = RecordingQuerySet.as_manager()

    class Meta:
        verbose_name = _("Recording")
        verbose_name_plural = _("Recordings")
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["organization", "status", "-created_at"])]

    def __str__(self):
        return self.title

    @property
    def download_name(self):
        ext = os.path.splitext(self.file.name or "")[1]
        base = slugify(self.title) or "recording"
        return f"{base}{ext}"

    @property
    def label(self):
        """Human label: the voice part for voice guides, otherwise the type."""
        if self.kind == "voice_guide" and self.voice_part:
            return self.get_voice_part_display()
        return self.get_kind_display()

    @property
    def tone(self):
        """Colour key used by the UI (voice part for guides, otherwise the type)."""
        if self.kind == "voice_guide" and self.voice_part:
            return self.voice_part
        return self.kind

    @property
    def duration_display(self):
        if not self.duration:
            return ""
        total = int(round(self.duration))
        hours, rest = divmod(total, 3600)
        minutes, seconds = divmod(rest, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    @property
    def mini_bars(self):
        """Peaks downsampled to 40 bars (percent heights) for compact waveforms."""
        peaks = self.peaks or []
        if not peaks:
            return []
        count = 40
        n = len(peaks)
        bars = []
        for i in range(count):
            start = i * n // count
            end = max(start + 1, (i + 1) * n // count)
            bars.append(max(peaks[start:end] or [0]))
        top = max(bars) or 1
        return [max(8, round(v / top * 100)) for v in bars]


class ShareLink(models.Model):
    """Secret, revocable link that exposes recordings to people without an account."""

    token = models.CharField(_("token"), max_length=64, unique=True, default=_share_token)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="share_links",
        verbose_name=_("organization"),
    )
    recording = models.ForeignKey(
        Recording,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="share_links",
        verbose_name=_("recording"),
    )
    song = models.ForeignKey(
        Song,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="share_links",
        verbose_name=_("song"),
    )
    setlist = models.ForeignKey(
        SetList,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="share_links",
        verbose_name=_("set list"),
    )
    is_active = models.BooleanField(_("active"), default=True)
    allow_download = models.BooleanField(_("allow download"), default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="share_links",
        verbose_name=_("created by"),
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True)

    class Meta:
        verbose_name = _("Share link")
        verbose_name_plural = _("Share links")
        constraints = [
            models.CheckConstraint(
                name="sharelink_exactly_one_target",
                check=(
                    models.Q(recording__isnull=False, song__isnull=True, setlist__isnull=True)
                    | models.Q(recording__isnull=True, song__isnull=False, setlist__isnull=True)
                    | models.Q(recording__isnull=True, song__isnull=True, setlist__isnull=False)
                ),
            )
        ]

    def __str__(self):
        return f"{self.target} ({self.token[:6]}…)"

    @property
    def target(self):
        return self.recording or self.song or self.setlist

    @property
    def target_type(self):
        if self.recording_id:
            return "recording"
        if self.song_id:
            return "song"
        return "setlist"

    def recording_queryset(self):
        """Ready recordings this link exposes (unordered queryset)."""
        qs = Recording.objects.ready().filter(organization_id=self.organization_id)
        if self.recording_id:
            return qs.filter(pk=self.recording_id)
        if self.song_id:
            return qs.filter(song_id=self.song_id)
        return qs.filter(setlist_id=self.setlist_id)

    def recordings(self):
        """Ready recordings this link exposes, in listening order."""
        qs = self.recording_queryset().select_related("song", "setlist")
        if self.setlist_id:
            return order_setlist_recordings(self.setlist, qs)
        return sort_song_recordings(qs)


def order_setlist_recordings(setlist, recordings):
    """Sort a set list's recordings: full-show takes first, then by song order."""
    order = {s.song_id: s.order for s in setlist.songs.all()}
    return sorted(
        recordings.select_related("song"),
        key=lambda r: (
            0 if r.song_id is None else 1,
            order.get(r.song_id, 10_000),
            r.created_at,
        ),
    )


KIND_ORDER = {key: i for i, (key, _label) in enumerate(RECORDING_KIND_CHOICES)}
VOICE_ORDER = {key: i for i, (key, _label) in enumerate(VOICE_PART_CHOICES)}


def sort_song_recordings(recordings):
    """References first, then voice guides SATB, rehearsals and live takes (newest first)."""
    items = list(recordings)
    items.sort(key=lambda r: r.created_at, reverse=True)
    items.sort(key=lambda r: (KIND_ORDER.get(r.kind, 99), VOICE_ORDER.get(r.voice_part, 99)))
    return items
