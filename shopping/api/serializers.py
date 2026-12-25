import json
from typing import Any

from rest_framework import serializers

from accounts.models import ApiToken
from shopping.models import Event, Household, Invitation, Item, Member, Role, ShoppingList, State
from shopping.sync import HANDLERS


class Strict(serializers.Serializer[Any]):
    """Refuses unknown fields, so a typo is an error instead of a change that never happened."""

    def to_internal_value(self, data: Any) -> Any:
        values = super().to_internal_value(data)
        if unknown := set(data) - set(self.fields):
            raise serializers.ValidationError(dict.fromkeys(sorted(unknown), "Unknown field."))
        return values


# What the API returns


class HouseholdSerializer(serializers.ModelSerializer[Household]):
    class Meta:
        model = Household
        fields = ("id", "name", "created_at")


class MembershipSerializer(serializers.ModelSerializer[Member]):
    """A household, as seen by one of its members."""

    id = serializers.UUIDField(source="household.id")
    name = serializers.CharField(source="household.name")
    created_at = serializers.DateTimeField(source="household.created_at")
    member_id = serializers.UUIDField(source="pk")

    class Meta:
        model = Member
        fields = ("id", "name", "created_at", "member_id", "role")


class MemberSerializer(serializers.ModelSerializer[Member]):
    has_account = serializers.SerializerMethodField()

    class Meta:
        model = Member
        fields = ("id", "name", "role", "color", "has_account", "version")

    def get_has_account(self, member: Member) -> bool:
        return member.user_id is not None


class ListSerializer(serializers.ModelSerializer[ShoppingList]):
    class Meta:
        model = ShoppingList
        fields = (
            "id",
            "title",
            "important",
            "assignees",
            "created_by",
            "created_at",
            "updated_at",
            "version",
        )
        read_only_fields = fields


class ItemSerializer(serializers.ModelSerializer[Item]):
    class Meta:
        model = Item
        fields = (
            "id",
            "list",
            "text",
            "state",
            "important",
            "assignees",
            "created_by",
            "created_at",
            "bought_by",
            "bought_at",
            "delivered_by",
            "delivered_at",
            "updated_at",
            "version",
        )
        read_only_fields = fields


class EventSerializer(serializers.ModelSerializer[Event]):
    class Meta:
        model = Event
        fields = (
            "id",
            "at",
            "actor",
            "kind",
            "subject_type",
            "subject_id",
            "subject_text",
            "detail",
        )


class InvitationSerializer(serializers.ModelSerializer[Invitation]):
    class Meta:
        model = Invitation
        fields = ("id", "role", "member", "created_by", "created_at", "expires_at")


class NewInvitationSerializer(InvitationSerializer):
    token = serializers.CharField(help_text="Shown only now.")
    url = serializers.URLField(help_text="Link to accept it in a browser.")

    class Meta(InvitationSerializer.Meta):
        fields = (*InvitationSerializer.Meta.fields, "token", "url")  # type: ignore[assignment]


class TokenSerializer(serializers.ModelSerializer[ApiToken]):
    class Meta:
        model = ApiToken
        fields = ("id", "name", "created_at", "last_used_at")


class NewTokenSerializer(TokenSerializer):
    token = serializers.CharField(help_text="Shown only now.")

    class Meta(TokenSerializer.Meta):
        fields = (*TokenSerializer.Meta.fields, "token")  # type: ignore[assignment]


class MeSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    username = serializers.CharField()
    name = serializers.CharField(source="display_name")


# What the API accepts


class LoginSerializer(Strict):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=128, trim_whitespace=False)
    device_name = serializers.CharField(max_length=60)


class HouseholdWriteSerializer(Strict):
    name = serializers.CharField(max_length=60)


class MemberCreateSerializer(Strict):
    name = serializers.CharField(max_length=40)
    # An owner needs an account, and this person does not have one yet.
    role = serializers.ChoiceField(choices=[Role.MEMBER, Role.VIEWER], default=Role.MEMBER)


class MemberPatchSerializer(Strict):
    name = serializers.CharField(max_length=40, required=False)
    role = serializers.ChoiceField(choices=Role.choices, required=False)
    color = serializers.IntegerField(min_value=0, max_value=Member.COLORS - 1, required=False)


class InvitationCreateSerializer(Strict):
    role = serializers.ChoiceField(choices=Role.choices, default=Role.MEMBER)
    member = serializers.UUIDField(
        required=False, help_text="Give an account to this person, who is already in the household."
    )


class InvitationAcceptSerializer(Strict):
    token = serializers.CharField(max_length=100)


def people(**options: Any) -> serializers.ListField:
    return serializers.ListField(child=serializers.UUIDField(), max_length=100, **options)


class ListCreateSerializer(Strict):
    title = serializers.CharField(max_length=200)
    important = serializers.BooleanField(default=False)
    assignees = people(required=False)


class ListCreateWithIdSerializer(ListCreateSerializer):
    id = serializers.UUIDField(required=False, help_text="Choose it to be able to retry safely.")


class ListPatchSerializer(Strict):
    title = serializers.CharField(max_length=200, required=False)
    important = serializers.BooleanField(required=False)
    assignees = people(required=False)


class ItemCreateSerializer(Strict):
    text = serializers.CharField(max_length=200)
    list = serializers.UUIDField(required=False, allow_null=True)
    important = serializers.BooleanField(default=False)
    assignees = people(required=False, help_text="By default, the same people as its list.")


class ItemCreateWithIdSerializer(ItemCreateSerializer):
    id = serializers.UUIDField(required=False, help_text="Choose it to be able to retry safely.")


class ItemPatchSerializer(Strict):
    text = serializers.CharField(max_length=200, required=False)
    list = serializers.UUIDField(required=False, allow_null=True)
    important = serializers.BooleanField(required=False)
    assignees = people(required=False)
    state = serializers.ChoiceField(choices=State.choices, required=False)
    by = serializers.UUIDField(
        required=False, help_text="Who bought or delivered it, if it was not you."
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if "by" in attrs and "state" not in attrs:
            raise serializers.ValidationError({"by": "Only together with state."})
        return attrs


class ItemFilterSerializer(serializers.Serializer[Any]):
    state = serializers.ChoiceField(choices=State.choices, required=False)
    list = serializers.UUIDField(required=False)
    loose = serializers.BooleanField(required=False, help_text="Only items outside of any list.")
    assignee = serializers.UUIDField(required=False)


class EventFilterSerializer(serializers.Serializer[Any]):
    subject = serializers.UUIDField(required=False, help_text="An item, a list or a member.")


# Sync

OPERATION_DATA: dict[str, type[Strict]] = {
    "item.create": ItemCreateSerializer,
    "item.update": ItemPatchSerializer,
    "item.delete": Strict,
    "list.create": ListCreateSerializer,
    "list.update": ListPatchSerializer,
    "list.delete": Strict,
}


class OperationSerializer(Strict):
    id = serializers.UUIDField(help_text="A new one per change. Repeat it when retrying.")
    type = serializers.ChoiceField(choices=list(HANDLERS))
    target = serializers.UUIDField(help_text="The id of the item or list.")
    at = serializers.DateTimeField(help_text="When the person did it.")
    base_version = serializers.IntegerField(
        min_value=0,
        default=0,
        help_text="The version the device had. 0 if it never got one from the server.",
    )
    cursor = serializers.CharField(
        default="",
        allow_blank=True,
        max_length=60,
        help_text="For list.delete: the cursor the device had. Items it had not seen are kept.",
    )
    data = serializers.DictField(  # type: ignore[assignment]
        default=dict, help_text="The same fields as in POST or PATCH."
    )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        data = OPERATION_DATA[attrs["type"]](data=attrs["data"])
        # Not an error of the whole request: one bad change must not block the ones behind it.
        if not data.is_valid():
            return attrs | {"invalid": json.dumps(data.errors)}
        return attrs | {"data": dict(data.validated_data)}


class PushSerializer(Strict):
    device = serializers.UUIDField(help_text="Random id of this installation.")
    operations = OperationSerializer(  # type: ignore[call-arg]
        many=True, allow_empty=False, max_length=100
    )


class OperationResultSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    status = serializers.ChoiceField(choices=["applied", "unchanged", "conflict", "rejected"])
    conflicts = serializers.ListField(
        child=serializers.CharField(),
        help_text="Fields that kept the value someone else gave them.",
    )
    code = serializers.CharField(allow_null=True)
    detail = serializers.CharField(allow_null=True)


class PushResultSerializer(serializers.Serializer[Any]):
    results = OperationResultSerializer(many=True)


class PullQuerySerializer(serializers.Serializer[Any]):
    cursor = serializers.CharField(required=False, allow_blank=True, max_length=60)
    limit = serializers.IntegerField(min_value=1, max_value=500, default=200)


class ChangeSerializer(serializers.Serializer[Any]):
    type = serializers.ChoiceField(choices=["member", "list", "item"])
    id = serializers.UUIDField()
    deleted = serializers.BooleanField()
    member = MemberSerializer(required=False)
    list = ListSerializer(required=False)
    item = ItemSerializer(required=False)


class PullSerializer(serializers.Serializer[Any]):
    household = HouseholdSerializer()
    changes = ChangeSerializer(many=True)
    cursor = serializers.CharField()
    has_more = serializers.BooleanField()
