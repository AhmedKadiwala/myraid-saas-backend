from django.core.management.base import BaseCommand

from apps.core.sheets_sync import sync_module_tracker


class Command(BaseCommand):
    help = "Idempotently synchronize docs/module_registry.yaml and E2E tracker tabs to Google Sheets."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Preview sync payload without writing to Google Sheets.")

    def handle(self, *args, **options):
        result = sync_module_tracker(dry_run=bool(options.get("dry_run")))
        if result.get("synced"):
            self.stdout.write(self.style.SUCCESS(result["message"]))
        else:
            self.stdout.write(self.style.WARNING(result["message"]))
