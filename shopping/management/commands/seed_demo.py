from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import User
from shopping import services
from shopping.models import Household, Item, Member, Role, State

# title, important, people, [(text, state, who bought, who delivered)]
LISTS: list[tuple[str, bool, list[str], list[tuple[str, State, str, str]]]] = [
    (
        "Mercado del sábado",
        True,
        ["marta", "tomas"],
        [
            ("Arroz, 5 kg", State.DELIVERED, "tomas", "tomas"),
            ("Aceite", State.BOUGHT, "marta", ""),
            ("Azúcar", State.BOUGHT, "marta", ""),
            ("Fideos", State.PENDING, "", ""),
            ("Té de manzanilla", State.PENDING, "", ""),
        ],
    ),
    (
        "Para el departamento",
        False,
        ["ines"],
        [
            ("Escoba", State.DELIVERED, "tomas", "ines"),
            ("Bolsas de basura", State.PENDING, "", ""),
        ],
    ),
]
LOOSE: list[tuple[str, bool, list[str], State, str, str]] = [
    ("Pastillas para la presión", True, ["marta"], State.PENDING, "", ""),
    ("Pilas AA para el control", False, ["tomas", "ines"], State.PENDING, "", ""),
    ("Foco para el baño", False, [], State.PENDING, "", ""),
    ("Huevos, un maple", False, ["marta"], State.BOUGHT, "tomas", ""),
    ("Pasta dental", False, ["ines"], State.DELIVERED, "marta", "tomas"),
]
PEOPLE = {"marta": "Marta", "tomas": "Tomás", "ines": "Inés"}


class Command(BaseCommand):
    help = "Creates a made-up household with three accounts, to try the app."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--password", required=True, help="For the three accounts.")

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        if User.objects.filter(username__in=PEOPLE).exists():
            raise CommandError("The example accounts already exist.")
        users = {
            username: User.objects.create_user(
                username, password=options["password"], first_name=name
            )
            for username, name in PEOPLE.items()
        }
        owner = services.create_household(users["marta"], "Casa de Marta")
        people = {"marta": owner}
        for username in ("tomas", "ines"):
            with services.writing(owner, "own") as writer:
                _, secret = services.invite(writer, Role.MEMBER)
            people[username] = services.accept_invitation(users[username], secret)
        with services.writing(owner, "own") as writer:
            services.add_member(writer, "Abuelo Raúl")

        for title, important, who, things in LISTS:
            with services.writing(owner) as writer:
                row, _ = services.create_list(
                    writer,
                    title=title,
                    important=important,
                    assignees=[people[name].pk for name in who],
                )
            for text, state, buyer, carrier in things:
                item = self.add(owner, text=text, list=row.pk)
                self.advance(item, state, people, buyer, carrier)
        for text, important, who, state, buyer, carrier in LOOSE:
            item = self.add(
                people["ines"],
                text=text,
                important=important,
                assignees=[people[name].pk for name in who],
            )
            self.advance(item, state, people, buyer, carrier)
        household = Household.objects.get(pk=owner.household_id)
        self.stdout.write(f"Household {household.pk}. Sign in as {', '.join(PEOPLE)}.")

    def add(self, member: Member, **values: Any) -> Item:
        with services.writing(member) as writer:
            return services.create_item(writer, **values)[0]

    def advance(
        self, item: Item, state: State, people: dict[str, Member], buyer: str, carrier: str
    ) -> None:
        for step, name in ((State.BOUGHT, buyer), (State.DELIVERED, carrier)):
            if name:
                with services.writing(people[name]) as writer:
                    services.update_entry(writer, item, {"state": step})
