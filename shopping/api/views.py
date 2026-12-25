import re
from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID

from django.contrib.auth import authenticate
from django.db.models import QuerySet
from django.urls import reverse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import exceptions
from rest_framework.generics import GenericAPIView
from rest_framework.pagination import CursorPagination
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.serializers import BaseSerializer
from rest_framework.views import APIView

from accounts import limits
from accounts.models import ApiToken, User
from shopping import errors, services, sync
from shopping.api import serializers as s
from shopping.api.problems import PreconditionRequired, ProblemSerializer
from shopping.models import (
    Event,
    Household,
    Invitation,
    Item,
    Member,
    ShoppingList,
)
from shopping.services import Need

PROBLEM = OpenApiResponse(ProblemSerializer, description="Problem")
IF_MATCH = OpenApiParameter(
    "If-Match", str, OpenApiParameter.HEADER, required=True, description="The ETag you have, or *."
)


def documented[F: Callable[..., Response]](
    request: Any = None,
    response: Any = None,
    status: int = 200,
    query: list[Any] | None = None,
    if_match: bool = False,
    also: dict[int, Any] | None = None,
) -> Callable[[F], F]:
    responses: dict[Any, Any] = {status: response, **(also or {}), "4XX": PROBLEM}
    parameters = [*(query or []), *([IF_MATCH] if if_match else [])]
    decorator: Callable[[F], F] = extend_schema(
        request=request, responses=responses, parameters=parameters
    )
    return decorator


def validated(serializer: type[BaseSerializer[Any]], data: Any) -> dict[str, Any]:
    checked = serializer(data=data)
    checked.is_valid(raise_exception=True)
    result: dict[str, Any] = checked.validated_data
    return result


def expected_version(request: Request) -> int | None:
    value = request.headers.get("If-Match")
    if value is None:
        raise PreconditionRequired
    if value.strip() == "*":
        return None
    # Proxies that compress turn a strong ETag into a weak one.
    match = re.fullmatch(r'(?:W/)?"(\d{1,9})"', value.strip())
    if not match:
        raise errors.StaleVersion
    return int(match[1])


def tagged(data: Any, version: int, status: int = 200) -> Response:
    return Response(data, status, headers={"ETag": f'"{version}"'})


def signed_in(request: Request) -> User:
    if not isinstance(request.user, User):
        raise exceptions.NotAuthenticated
    return request.user


class Pages(CursorPagination):
    page_size = 50
    max_page_size = 200
    page_size_query_param = "limit"


class PagedView(GenericAPIView[Any]):
    pagination_class: type[Pages] | None = Pages

    def page(self, queryset: QuerySet[Any], *ordering: str) -> Response:
        paginator = Pages()
        paginator.ordering = ordering
        rows = paginator.paginate_queryset(queryset, self.request, self)
        return paginator.get_paginated_response(self.get_serializer(rows, many=True).data)


class HouseholdView(PagedView):
    """Base of everything under /households/{household_id}/.

    It finds the member before running the endpoint: nobody else gets past this point, and the
    endpoints only query through `self.household`."""

    needs: dict[str, Need] = {"GET": "look"}
    member: Member

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        super().initial(request, *args, **kwargs)
        self.member = services.membership(signed_in(request), kwargs["household_id"])
        services.check_role(self.member, self.needs.get(request.method or "", "edit"))

    @property
    def household(self) -> Household:
        return self.member.household


# Accounts


class TokensView(PagedView):
    serializer_class = s.TokenSerializer
    queryset = ApiToken.objects.none()

    def get_permissions(self) -> Sequence[Any]:
        return [AllowAny()] if self.request.method == "POST" else super().get_permissions()

    def get_authenticators(self) -> list[Any]:
        # An expired token must not prevent someone from signing in again.
        if self.request is None or self.request.method == "POST":
            return []
        return super().get_authenticators()

    @documented(response=s.TokenSerializer(many=True))
    def get(self, request: Request) -> Response:
        """Devices where you are signed in."""
        tokens = ApiToken.objects.filter(user=signed_in(request))
        return self.page(tokens, "-created_at", "id")

    @extend_schema(auth=[])
    @documented(s.LoginSerializer, s.NewTokenSerializer, 201)
    def post(self, request: Request) -> Response:
        """Sign in on a device."""
        data = validated(s.LoginSerializer, request.data)
        limits.hit_login(request, data["username"])
        user = authenticate(request, username=data["username"], password=data["password"])
        if not isinstance(user, User):
            raise errors.WrongCredentials
        token, secret = ApiToken.issue(user, data["device_name"])
        return Response(s.TokenSerializer(token).data | {"token": secret}, 201)


class TokenView(APIView):
    @documented(status=204)
    def delete(self, request: Request, token_id: UUID) -> Response:
        """Sign out of a device."""
        deleted, _ = ApiToken.objects.filter(pk=token_id, user=signed_in(request)).delete()
        if not deleted:
            raise errors.NotFound
        return Response(status=204)


class MeView(APIView):
    @documented(response=s.MeSerializer)
    def get(self, request: Request) -> Response:
        return Response(s.MeSerializer(signed_in(request)).data)


# Households and people


class HouseholdsView(PagedView):
    serializer_class = s.MembershipSerializer
    queryset = Member.objects.none()

    @documented(response=s.MembershipSerializer(many=True))
    def get(self, request: Request) -> Response:
        """The households you belong to."""
        mine = Member.objects.alive().filter(user=signed_in(request))
        return self.page(mine.select_related("household"), "created_at", "id")

    @documented(s.HouseholdWriteSerializer, s.MembershipSerializer, 201)
    def post(self, request: Request) -> Response:
        data = validated(s.HouseholdWriteSerializer, request.data)
        member = services.create_household(signed_in(request), data["name"])
        return Response(self.get_serializer(member).data, 201)


class HouseholdDetailView(HouseholdView):
    serializer_class = s.MembershipSerializer
    pagination_class = None
    needs = {"GET": "look", "PATCH": "own", "DELETE": "own"}

    @documented(response=s.MembershipSerializer)
    def get(self, request: Request, household_id: UUID) -> Response:
        return Response(self.get_serializer(self.member).data)

    @documented(s.HouseholdWriteSerializer, s.MembershipSerializer)
    def patch(self, request: Request, household_id: UUID) -> Response:
        data = validated(s.HouseholdWriteSerializer, request.data)
        self.household.name = services.clean_text(data["name"], 60)
        self.household.save(update_fields=["name"])
        return Response(self.get_serializer(self.member).data)

    @documented(status=204)
    def delete(self, request: Request, household_id: UUID) -> Response:
        """Deletes the household and everything in it, for good."""
        services.delete_household(self.member)
        return Response(status=204)


class MembersView(HouseholdView):
    serializer_class = s.MemberSerializer
    needs = {"GET": "look", "POST": "own"}

    @documented(response=s.MemberSerializer(many=True))
    def get(self, request: Request, household_id: UUID) -> Response:
        return self.page(
            Member.objects.alive().filter(household=self.household), "created_at", "id"
        )

    @documented(s.MemberCreateSerializer, s.MemberSerializer, 201)
    def post(self, request: Request, household_id: UUID) -> Response:
        """Adds someone without an account, so that things can be assigned to them."""
        data = validated(s.MemberCreateSerializer, request.data)
        with services.writing(self.member, "own") as writer:
            member = services.add_member(writer, **data)
        return tagged(self.get_serializer(member).data, member.version, 201)


class MemberView(HouseholdView):
    serializer_class = s.MemberSerializer
    pagination_class = None
    needs = {"PATCH": "look", "DELETE": "look"}  # everyone can change themselves

    def find(self, member_id: UUID) -> Member:
        member = Member.objects.filter(household=self.household, pk=member_id).first()
        if member is None:
            raise errors.NotFound
        return member

    def need(self, member_id: UUID, data: dict[str, Any]) -> Need:
        return "look" if member_id == self.member.pk and "role" not in data else "own"

    @documented(s.MemberPatchSerializer, s.MemberSerializer, if_match=True)
    def patch(self, request: Request, household_id: UUID, member_id: UUID) -> Response:
        """Owners change anyone. Others change their own name and color."""
        version = expected_version(request)
        data = validated(s.MemberPatchSerializer, request.data)
        with services.writing(self.member, self.need(member_id, data)) as writer:
            member = self.find(member_id)
            services.check_version(member, version)
            services.update_member(writer, member, data)
        return tagged(self.get_serializer(member).data, member.version)

    @documented(status=204)
    def delete(self, request: Request, household_id: UUID, member_id: UUID) -> Response:
        """Owners remove anyone. Others can leave."""
        with services.writing(self.member, self.need(member_id, {})) as writer:
            services.remove_member(writer, self.find(member_id))
        return Response(status=204)


class InvitationsView(HouseholdView):
    serializer_class = s.InvitationSerializer
    needs = {"GET": "own", "POST": "own"}

    @documented(response=s.InvitationSerializer(many=True))
    def get(self, request: Request, household_id: UUID) -> Response:
        """Invitations that nobody has accepted yet."""
        return self.page(
            Invitation.objects.filter(household=self.household, accepted_at=None),
            "-created_at",
            "id",
        )

    @documented(s.InvitationCreateSerializer, s.NewInvitationSerializer, 201)
    def post(self, request: Request, household_id: UUID) -> Response:
        """Creates a link that works once, for seven days."""
        data = validated(s.InvitationCreateSerializer, request.data)
        with services.writing(self.member, "own") as writer:
            someone = data.get("member")
            member = (
                services.find_members(self.household, [someone], "member")[0] if someone else None
            )
            invitation, secret = services.invite(writer, data["role"], member)
        url = request.build_absolute_uri(reverse("web:invitation", args=[secret]))
        body = self.get_serializer(invitation).data | {"token": secret, "url": url}
        return Response(body, 201)


class InvitationView(HouseholdView):
    serializer_class = s.InvitationSerializer
    pagination_class = None
    needs = {"DELETE": "own"}

    @documented(status=204)
    def delete(self, request: Request, household_id: UUID, invitation_id: UUID) -> Response:
        deleted, _ = Invitation.objects.filter(
            household=self.household, pk=invitation_id, accepted_at=None
        ).delete()
        if not deleted:
            raise errors.NotFound
        return Response(status=204)


class InvitationAcceptView(APIView):
    @documented(s.InvitationAcceptSerializer, s.MembershipSerializer)
    def post(self, request: Request) -> Response:
        user = signed_in(request)
        limits.hit(limits.INVITATION, str(user.pk))
        data = validated(s.InvitationAcceptSerializer, request.data)
        member = services.accept_invitation(user, data["token"])
        return Response(s.MembershipSerializer(member).data)


# Lists and items


class ListsView(HouseholdView):
    serializer_class = s.ListSerializer

    @documented(response=s.ListSerializer(many=True))
    def get(self, request: Request, household_id: UUID) -> Response:
        lists = ShoppingList.objects.alive().filter(household=self.household)
        return self.page(lists.prefetch_related("assignees"), "created_at", "id")

    @documented(s.ListCreateWithIdSerializer, s.ListSerializer, 201, also={200: s.ListSerializer})
    def post(self, request: Request, household_id: UUID) -> Response:
        """Answers 200 with the existing list when the id was already created."""
        data = validated(s.ListCreateWithIdSerializer, request.data)
        with services.writing(self.member) as writer:
            row, created = services.create_list(writer, **data)
            services.check_version(row, None)
        return tagged(self.get_serializer(row).data, row.version, 201 if created else 200)


class ItemsView(HouseholdView):
    serializer_class = s.ItemSerializer

    @documented(response=s.ItemSerializer(many=True), query=[s.ItemFilterSerializer])
    def get(self, request: Request, household_id: UUID) -> Response:
        wanted = validated(s.ItemFilterSerializer, request.query_params)
        items = Item.objects.alive().filter(household=self.household)
        if "state" in wanted:
            items = items.filter(state=wanted["state"])
        if "list" in wanted:
            items = items.filter(list=wanted["list"])
        if wanted.get("loose"):
            items = items.filter(list=None)
        if "assignee" in wanted:
            items = items.filter(assignees=wanted["assignee"])
        return self.page(items.prefetch_related("assignees"), "created_at", "id")

    @documented(s.ItemCreateWithIdSerializer, s.ItemSerializer, 201, also={200: s.ItemSerializer})
    def post(self, request: Request, household_id: UUID) -> Response:
        """Answers 200 with the existing item when the id was already created."""
        data = validated(s.ItemCreateWithIdSerializer, request.data)
        with services.writing(self.member) as writer:
            row, created = services.create_item(writer, **data)
            services.check_version(row, None)
        return tagged(self.get_serializer(row).data, row.version, 201 if created else 200)


class ListDetailView(HouseholdView):
    serializer_class = s.ListSerializer
    pagination_class = None

    @documented(response=s.ListSerializer)
    def get(self, request: Request, household_id: UUID, list_id: UUID) -> Response:
        row = services.find(ShoppingList, self.household, list_id)
        services.check_version(row, None)
        return tagged(self.get_serializer(row).data, row.version)

    @documented(s.ListPatchSerializer, s.ListSerializer, if_match=True)
    def patch(self, request: Request, household_id: UUID, list_id: UUID) -> Response:
        version = expected_version(request)
        changes = validated(s.ListPatchSerializer, request.data)
        with services.writing(self.member) as writer:
            row = services.find(ShoppingList, self.household, list_id)
            services.check_version(row, version)
            services.update_entry(writer, row, changes)
        return tagged(self.get_serializer(row).data, row.version)

    @documented(status=204, if_match=True)
    def delete(self, request: Request, household_id: UUID, list_id: UUID) -> Response:
        """Deletes the list and its items."""
        version = expected_version(request)
        with services.writing(self.member) as writer:
            row = services.find(ShoppingList, self.household, list_id)
            if not row.deleted_at:
                services.check_version(row, version)
                services.delete_list(writer, row)
        return Response(status=204)


class ItemDetailView(HouseholdView):
    serializer_class = s.ItemSerializer
    pagination_class = None

    @documented(response=s.ItemSerializer)
    def get(self, request: Request, household_id: UUID, item_id: UUID) -> Response:
        row = services.find(Item, self.household, item_id)
        services.check_version(row, None)
        return tagged(self.get_serializer(row).data, row.version)

    @documented(s.ItemPatchSerializer, s.ItemSerializer, if_match=True)
    def patch(self, request: Request, household_id: UUID, item_id: UUID) -> Response:
        """Changes any field. Setting `state` records who did it and when."""
        version = expected_version(request)
        changes = validated(s.ItemPatchSerializer, request.data)
        by = changes.pop("by", None)
        with services.writing(self.member) as writer:
            row = services.find(Item, self.household, item_id)
            services.check_version(row, version)
            services.update_entry(writer, row, changes, by=by)
        return tagged(self.get_serializer(row).data, row.version)

    @documented(status=204, if_match=True)
    def delete(self, request: Request, household_id: UUID, item_id: UUID) -> Response:
        version = expected_version(request)
        with services.writing(self.member) as writer:
            row = services.find(Item, self.household, item_id)
            if not row.deleted_at:
                services.check_version(row, version)
                services.delete_item(writer, row)
        return Response(status=204)


class HistoryView(HouseholdView):
    serializer_class = s.EventSerializer

    @documented(response=s.EventSerializer(many=True), query=[s.EventFilterSerializer])
    def get(self, request: Request, household_id: UUID) -> Response:
        """What happened, newest first."""
        wanted = validated(s.EventFilterSerializer, request.query_params)
        events = Event.objects.filter(household=self.household)
        if "subject" in wanted:
            events = events.filter(subject_id=wanted["subject"])
        return self.page(events, "-id")


# Sync


class SyncView(HouseholdView):
    pagination_class = None
    serializer_class = s.PullSerializer

    @documented(response=s.PullSerializer, query=[s.PullQuerySerializer])
    def get(self, request: Request, household_id: UUID) -> Response:
        """What changed since the cursor. Without one, everything."""
        query = validated(s.PullQuerySerializer, request.query_params)
        page = sync.pull(self.household, query.get("cursor"), query["limit"])
        changes = []
        for row in page.rows:
            change: dict[str, Any] = {"id": row.pk, "deleted": row.deleted_at is not None}
            match row:
                case Member():
                    # Someone who left is still named by the things they bought.
                    change |= {"type": "member", "member": s.MemberSerializer(row).data}
                case ShoppingList():
                    change |= {"type": "list"}
                    if not row.deleted_at:
                        change["list"] = s.ListSerializer(row).data
                case Item():
                    change |= {"type": "item"}
                    if not row.deleted_at:
                        change["item"] = s.ItemSerializer(row).data
            changes.append(change)
        return Response(
            {
                "household": s.HouseholdSerializer(page.household).data,
                "changes": changes,
                "cursor": page.cursor,
                "has_more": page.has_more,
            }
        )

    @documented(s.PushSerializer, s.PushResultSerializer)
    def post(self, request: Request, household_id: UUID) -> Response:
        """Sends what a device changed while offline. Safe to repeat. Answers one result per
        operation, in the same order."""
        data = validated(s.PushSerializer, request.data)
        results = sync.push(self.member, str(data["device"]), data["operations"])
        return Response({"results": results})
