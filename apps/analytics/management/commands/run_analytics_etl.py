from django.core.management.base import BaseCommand
from apps.analytics.etl import run_incremental_etl


class Command(BaseCommand):
    help = "Run incremental ETL from operational ERP tables into the Analytics star schema."

    def handle(self, *args, **options):
        res = run_incremental_etl()
        self.stdout.write(self.style.SUCCESS(f"Analytics ETL complete: {res['rows_upserted']} rows upserted."))
