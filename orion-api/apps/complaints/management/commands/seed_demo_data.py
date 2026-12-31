import os

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.complaints.services.demo_data_service import DemoDataService


class Command(BaseCommand):
    help = (
        'Creates fake demo complaints (source SEED-DEMO) with mock assessments and reviews '
        '(idempotent). Only runs when DEBUG=True or SEED_DEMO_DATA=1. Run seed_demo_users first.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--complaints', type=int, default=50, help='Number of complaints (default 50).')
        parser.add_argument('--seed', type=int, default=None, help='Seed for deterministic output.')
        parser.add_argument('--reset', action='store_true', help='Delete SEED-DEMO data before seeding.')

    def handle(self, *args, **options):
        if not (settings.DEBUG or os.getenv('SEED_DEMO_DATA') == '1'):
            self.stdout.write('Demo data skipped (DEBUG is off and SEED_DEMO_DATA is not 1).')
            return

        service = DemoDataService(seed=options['seed'])
        if options['reset']:
            self.stdout.write(f'Reset: {service.reset()} object(s) deleted.')
        if not service.reviewers():
            self.stdout.write('No magistrat/procureur account (run seed_demo_users): no complaint will be reviewed.')

        created, existing, _ = service.generate(max(options['complaints'], 0))
        self.stdout.write(f'Demo complaints: {created} created, {existing} already present.')
