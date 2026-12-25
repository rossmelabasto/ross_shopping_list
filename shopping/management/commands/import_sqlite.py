from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from shopping import legacy
from shopping.errors import DomainError
from shopping.models import Member, Role


class Command(BaseCommand):
    help = "Copies the SQLite database of the previous app to a household. Safe to repeat."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("database", type=Path)
        parser.add_argument("--household", required=True, help="Id of the household.")
        parser.add_argument(
            "--member",
            action="append",
            default=[],
            metavar="OLD=NAME",
            help="Who a person of the old app is here. They are added if nobody has that name.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not options["database"].is_file():
            raise CommandError("That database does not exist.")
        names = dict(pair.partition("=")[::2] for pair in options["member"])
        if not all(names.values()):
            raise CommandError("Write each person as --member old=Name")
        owner = (
            Member.objects.alive()
            .filter(household=options["household"], role=Role.OWNER)
            .select_related("household")
            .first()
        )
        if owner is None:
            raise CommandError("That household does not exist or has no owner.")
        try:
            report = legacy.copy(legacy.Source.read(options["database"]), owner, names)
        except (legacy.LegacyError, DomainError) as error:
            raise CommandError(str(error)) from error

        for what, count in sorted(report.done.items()):
            self.stdout.write(f"{count:6} {what}")
        for line in report.assumed:
            self.stdout.write(f"Assumed: {line}")
        for line in report.differences:
            self.stdout.write(f"Difference: {line}")
        self.stdout.write(f"{len(report.differences)} differences")
        if report.differences:
            raise CommandError("The copy is not equal to the original.")
