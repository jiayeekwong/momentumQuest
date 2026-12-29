"""Run an old data migration against the schema it was written for."""

import importlib

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


class HistoricalSchemaMixin:
    """Roll the database back to just after ``MIGRATION`` for each test.

    The merge migrations read columns that later migrations removed, so the
    current models can no longer exercise them. Use with TransactionTestCase.
    """

    MIGRATION = None

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([("scrape_jobs", self.MIGRATION)])
        executor.loader.build_graph()
        # Every applied migration, so models match the tables in other apps.
        applied = list(executor.recorder.applied_migrations())
        self.apps = executor.loader.project_state(applied, at_end=True).apps

    def tearDown(self):
        call_command("migrate", verbosity=0)
        super().tearDown()

    def model(self, app, name):
        return self.apps.get_model(app, name)

    def migration_module(self):
        return importlib.import_module(
            f"scrape_jobs.migrations.{self.MIGRATION}")
