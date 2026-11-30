from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.models import Recording


class Command(BaseCommand):
    help = "Delete recordings whose upload never completed."

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=int, default=24)

    def handle(self, *args, hours, **options):
        cutoff = timezone.now() - timedelta(hours=hours)
        stale = Recording.objects.filter(status="pending", created_at__lt=cutoff)
        count = 0
        for recording in stale:
            recording.delete()
            count += 1
        self.stdout.write(self.style.SUCCESS(f"Deleted {count} unfinished upload(s)."))
