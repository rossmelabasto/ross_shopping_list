"""For looking and for fixing accounts. Lists and items are read only here, because a change that
does not go through `services` would never reach the devices."""

from typing import Any

from django.contrib import admin
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest

from shopping.models import Event, Household, Invitation, Item, Member, ShoppingList


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(Household)
class HouseholdAdmin(ReadOnly):
    list_display = ("name", "people", "created_at")
    search_fields = ("name", "id")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Household]:
        alive = Q(member__deleted_at=None)
        return Household.objects.annotate(people=Count("member", filter=alive))

    @admin.display(ordering="people")
    def people(self, household: Any) -> int:
        return int(household.people)


@admin.register(Member)
class MemberAdmin(ReadOnly):
    list_display = ("name", "household", "user", "role", "deleted_at")
    list_filter = ("role",)
    list_select_related = ("household", "user")
    search_fields = ("name", "user__username", "household__name")


@admin.register(ShoppingList)
class ShoppingListAdmin(ReadOnly):
    list_display = ("title", "household", "created_by", "created_at", "deleted_at")
    list_select_related = ("household", "created_by")
    search_fields = ("title", "household__name")


@admin.register(Item)
class ItemAdmin(ReadOnly):
    list_display = ("text", "household", "state", "created_by", "created_at", "deleted_at")
    list_filter = ("state",)
    list_select_related = ("household", "created_by")
    search_fields = ("text", "household__name")


@admin.register(Event)
class EventAdmin(ReadOnly):
    list_display = ("at", "household", "actor", "kind", "subject_text")
    list_filter = ("kind",)
    list_select_related = ("household", "actor")
    search_fields = ("subject_text", "household__name")


@admin.register(Invitation)
class InvitationAdmin(ReadOnly):
    list_display = ("household", "role", "created_by", "expires_at", "accepted_at")
    list_select_related = ("household", "created_by")
