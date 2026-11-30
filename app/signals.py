from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver

from .models import Recording, Song, UserProfile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        UserProfile.objects.get_or_create(user=instance)


@receiver(pre_delete, sender=Song)
def delete_song_only_recordings(sender, instance, **kwargs):
    """Reference recordings go with their song; show recordings stay in the set list."""
    for recording in Recording.objects.filter(song=instance, setlist__isnull=True):
        recording.delete()


@receiver(post_delete, sender=Recording)
def delete_recording_file(sender, instance, **kwargs):
    """Remove the audio file from storage once the row is gone (also on cascades)."""
    if not instance.file:
        return
    storage, name = instance.file.storage, instance.file.name

    def _delete():
        try:
            storage.delete(name)
        except Exception:  # storage hiccups must never break a delete
            pass

    transaction.on_commit(_delete)
