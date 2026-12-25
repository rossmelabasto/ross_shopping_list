from typing import Any

from django import forms
from django.contrib.auth.forms import BaseUserCreationForm
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from shopping.models import Item, Member, Role, ShoppingList
from web.context import TEXT_SIZES, THEMES


class EntryForm(forms.Form):
    important = forms.BooleanField(label=_("Important"), required=False)
    assignees = forms.MultipleChoiceField(
        label=_("Who"), required=False, widget=forms.CheckboxSelectMultiple
    )

    def __init__(self, *args: Any, member: Member, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        people = Member.objects.alive().filter(household=member.household)
        self.fields["assignees"].choices = [  # type: ignore[attr-defined]
            (str(person.pk), person.name) for person in people
        ]


class ItemForm(EntryForm):
    text = forms.CharField(label=_("What do we need?"), max_length=200)
    list = forms.ChoiceField(label=_("List"), required=False)

    field_order = ["text", "list", "assignees", "important"]

    def __init__(self, *args: Any, member: Member, **kwargs: Any) -> None:
        super().__init__(*args, member=member, **kwargs)
        lists = ShoppingList.objects.alive().filter(household=member.household)
        self.fields["list"].choices = [  # type: ignore[attr-defined]
            ("", _("No list")),
            *((str(row.pk), row.title) for row in lists),
        ]

    def changes(self) -> dict[str, Any]:
        return self.cleaned_data | {"list": self.cleaned_data["list"] or None}

    @classmethod
    def editing(cls, item: Item, member: Member) -> ItemForm:
        return cls(
            member=member,
            initial={
                "text": item.text,
                "list": str(item.list_id or ""),
                "important": item.important,
                "assignees": [str(person.pk) for person in item.assignees.all()],
            },
        )


class ListForm(EntryForm):
    title = forms.CharField(label=_("Name of the list"), max_length=200)

    field_order = ["title", "items", "assignees", "important"]


class NewListForm(ListForm):
    items = forms.CharField(
        label=_("What goes in it"),
        help_text=_("One thing per line."),
        required=False,
        max_length=10_000,
        widget=forms.Textarea(attrs={"rows": 7}),
    )

    def clean_items(self) -> list[str]:
        lines = [" ".join(line.split()) for line in self.cleaned_data["items"].splitlines()]
        lines = [line for line in lines if line]
        if len(lines) > 100:
            raise forms.ValidationError(_("At most 100 things at a time."))
        if any(len(line) > 200 for line in lines):
            raise forms.ValidationError(_("One of the lines is too long."))
        return lines


class HouseholdForm(forms.Form):
    name = forms.CharField(
        label=_("Name of the household"),
        max_length=60,
        widget=forms.TextInput(attrs={"placeholder": _("Home")}),
    )


class PersonForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=40)


class InviteForm(forms.Form):
    role = forms.ChoiceField(label=_("Can"), choices=Role.choices, initial=Role.MEMBER)
    member = forms.UUIDField(required=False, widget=forms.HiddenInput)


class SignupForm(BaseUserCreationForm):
    first_name = forms.CharField(label=_("Your name"), max_length=40)

    field_order = ["first_name", "username", "password1", "password2"]

    class Meta:
        model = User
        fields = ("first_name", "username")


class AppearanceForm(forms.Form):
    theme = forms.ChoiceField(choices=[(name, name) for name in THEMES])
    text_size = forms.ChoiceField(choices=[(name, name) for name in TEXT_SIZES])
