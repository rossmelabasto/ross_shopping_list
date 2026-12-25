from collections.abc import Callable
from functools import wraps
from typing import Any, cast
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET, require_POST

from accounts import limits
from accounts.models import ApiToken, User
from shopping import errors, services
from shopping.models import Event, Invitation, Item, Member, Role, ShoppingList, State
from web.board import board
from web.context import TEXT_SIZES, THEMES
from web.forms import (
    AppearanceForm,
    HouseholdForm,
    InviteForm,
    ItemForm,
    ListForm,
    NewListForm,
    PersonForm,
    SignupForm,
)

YEAR = 60 * 60 * 24 * 365


def signed_in(request: HttpRequest) -> User:
    return cast(User, request.user)  # every caller is behind login_required


def in_household(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Same door as the API: outsiders get a 404, and the view receives the member."""

    @login_required
    @wraps(view)
    def wrapped(request: HttpRequest, household_id: UUID, **kwargs: Any) -> HttpResponse:
        try:
            member = services.membership(signed_in(request), household_id)
            return view(request, member, **kwargs)
        except errors.NotFound as error:
            raise Http404 from error
        except errors.DomainError as error:
            messages.error(request, str(error.detail))
            return back_to_board(request, member)

    return wrapped


def filters(request: HttpRequest) -> dict[str, str]:
    return {name: request.GET[name] for name in ("tab", "who") if request.GET.get(name)}


def board_url(member: Member, query: dict[str, str]) -> str:
    url = reverse("web:board", args=[member.household_id])
    return f"{url}?{urlencode(query)}" if query else url


def back_to_board(request: HttpRequest, member: Member) -> HttpResponse:
    """The board alone for htmx, or a redirect for a browser without JavaScript."""
    query = filters(request)
    if request.headers.get("HX-Request") != "true":
        return redirect(board_url(member, query))
    # The writer worked on its own copy of the household, so this one is out of date.
    member.household.refresh_from_db()
    context = board(member, query.get("tab", ""), query.get("who", ""))
    return render(request, "web/board.html#board", context)


@login_required
@require_GET
def home(request: HttpRequest) -> HttpResponse:
    households = list(
        Member.objects.alive().filter(user=signed_in(request)).select_related("household")
    )
    if not households:
        return redirect("web:new-household")
    if "all" not in request.GET:
        last = request.COOKIES.get("household")
        chosen = next((m for m in households if str(m.household_id) == last), households[0])
        return redirect("web:board", chosen.household_id)
    return render(request, "web/households.html", {"memberships": households})


@login_required
def new_household(request: HttpRequest) -> HttpResponse:
    form = HouseholdForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        member = services.create_household(signed_in(request), form.cleaned_data["name"])
        return redirect("web:board", member.household_id)
    return render(request, "web/new_household.html", {"form": form})


# The board


@require_GET
@in_household
def board_page(request: HttpRequest, member: Member) -> HttpResponse:
    if request.headers.get("HX-Request") == "true":
        if request.GET.get("seq") == str(member.household.seq):
            return HttpResponse(status=204)
        return back_to_board(request, member)
    context = board(member, request.GET.get("tab", ""), request.GET.get("who", ""))
    response = render(request, "web/board.html", context | {"form": ItemForm(member=member)})
    response.set_cookie(
        "household",
        str(member.household_id),
        max_age=YEAR,
        secure=settings.HTTPS,
        httponly=True,
        samesite="Lax",
    )
    return response


@require_POST
@in_household
def add_item(request: HttpRequest, member: Member) -> HttpResponse:
    form = ItemForm(request.POST, member=member)
    if not form.is_valid():
        raise errors.Invalid(_("Write what we need."))
    changes = form.changes()
    if changes["list"] and not changes["assignees"]:
        del changes["assignees"]  # the same people as the list
    with services.writing(member) as writer:
        item, _created = services.create_item(writer, **changes)
    messages.success(request, _("Added: %(thing)s") % {"thing": item.text})
    return back_to_board(request, member)


STATE_MESSAGES = {
    State.PENDING: gettext_lazy("Back on the list: %(thing)s"),
    State.BOUGHT: gettext_lazy("Bought: %(thing)s"),
    State.DELIVERED: gettext_lazy("Delivered: %(thing)s"),
}


@require_POST
@in_household
def set_state(request: HttpRequest, member: Member, item_id: UUID) -> HttpResponse:
    state, version = request.POST.get("state"), request.POST.get("version", "")
    if state not in State.values:
        raise errors.Invalid
    with services.writing(member) as writer:
        item = services.find(Item, member.household, item_id)
        outcome = services.update_entry(
            writer,
            item,
            {"state": state},
            base_version=int(version) if version.isdecimal() else None,
        )
    if outcome.conflicts:
        messages.error(request, str(errors.StaleVersion.detail))
    elif outcome.changed:
        text = STATE_MESSAGES[State(state)] % {"thing": item.text}
        # The template turns the id into an Undo button.
        messages.success(request, text, extra_tags=str(item.pk) if state != State.PENDING else "")
    else:
        messages.info(request, _("It was already done: %(thing)s") % {"thing": item.text})
    return back_to_board(request, member)


# One item, one list


def save_entry[T: (Item, ShoppingList)](
    request: HttpRequest, member: Member, row: T, changes: dict[str, Any]
) -> bool:
    """Same rule as an offline device: fields that someone else changed meanwhile are kept."""
    version = request.POST.get("version", "")
    if not version.isdecimal():
        raise errors.Invalid
    with services.writing(member) as writer:
        fresh = services.find(type(row), member.household, row.pk)
        outcome = services.update_entry(writer, fresh, changes, base_version=int(version))
    if outcome.conflicts:
        messages.error(
            request,
            _("Someone changed this at the same time and their version was kept. Check it."),
        )
        return False
    messages.success(request, _("Saved."))
    return True


@in_household
def item_page(request: HttpRequest, member: Member, item_id: UUID) -> HttpResponse:
    item = services.find(Item, member.household, item_id)
    services.check_version(item, None)
    form = ItemForm.editing(item, member)
    if request.method == "POST":
        form = ItemForm(request.POST, member=member)
        if form.is_valid():
            saved = save_entry(request, member, item, form.changes())
            return (
                back_to_board(request, member)
                if saved
                else redirect("web:item", member.household_id, item.pk)
            )
    events = Event.objects.filter(household=member.household, subject_id=item.pk)
    return render(
        request,
        "web/item.html",
        {
            "member": member,
            "household": member.household,
            "item": item,
            "form": form,
            "events": events.select_related("actor")[:20],
        },
    )


@require_POST
@in_household
def delete_item(request: HttpRequest, member: Member, item_id: UUID) -> HttpResponse:
    with services.writing(member) as writer:
        item = services.find(Item, member.household, item_id)
        services.delete_item(writer, item)
    messages.success(request, _("Deleted: %(thing)s") % {"thing": item.text})
    return back_to_board(request, member)


@in_household
def new_list(request: HttpRequest, member: Member) -> HttpResponse:
    services.check_role(member, "edit")
    form = NewListForm(request.POST or None, member=member)
    if request.method == "POST" and form.is_valid():
        values = dict(form.cleaned_data)
        texts = values.pop("items")
        with services.writing(member) as writer:
            row, _created = services.create_list(writer, **values)
            for text in texts:
                services.create_item(writer, text=text, list=row.pk)
        messages.success(request, _("New list: %(thing)s") % {"thing": row.title})
        return back_to_board(request, member)
    return render(
        request,
        "web/list.html",
        {"member": member, "household": member.household, "form": form},
    )


@in_household
def list_page(request: HttpRequest, member: Member, list_id: UUID) -> HttpResponse:
    row = services.find(ShoppingList, member.household, list_id)
    services.check_version(row, None)
    form = ListForm(
        request.POST or None,
        member=member,
        initial={
            "title": row.title,
            "important": row.important,
            "assignees": [str(person.pk) for person in row.assignees.all()],
        },
    )
    if request.method == "POST" and form.is_valid():
        saved = save_entry(request, member, row, form.cleaned_data)
        return (
            back_to_board(request, member)
            if saved
            else redirect("web:list", member.household_id, row.pk)
        )
    return render(
        request,
        "web/list.html",
        {"member": member, "household": member.household, "form": form, "list": row},
    )


@require_POST
@in_household
def delete_list(request: HttpRequest, member: Member, list_id: UUID) -> HttpResponse:
    with services.writing(member) as writer:
        row = services.find(ShoppingList, member.household, list_id)
        services.delete_list(writer, row)
    messages.success(request, _("Deleted: %(thing)s") % {"thing": row.title})
    return back_to_board(request, member)


@require_GET
@in_household
def history(request: HttpRequest, member: Member) -> HttpResponse:
    events = Event.objects.filter(household=member.household).select_related("actor")
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "web/history.html",
        {"member": member, "household": member.household, "page": page},
    )


# People


@require_GET
@in_household
def people(request: HttpRequest, member: Member) -> HttpResponse:
    pending = Invitation.objects.filter(household=member.household, accepted_at=None)
    return render(
        request,
        "web/people.html",
        {
            "member": member,
            "household": member.household,
            "people": Member.objects.alive().filter(household=member.household),
            "invitations": pending.select_related("member") if member.is_owner else [],
            "roles": Role.choices,
            "invite_form": InviteForm(),
            "person_form": PersonForm(),
            # Shown once, right after creating it.
            "invitation_url": request.session.pop("invitation_url", None),
        },
    )


@require_POST
@in_household
def add_person(request: HttpRequest, member: Member) -> HttpResponse:
    form = PersonForm(request.POST)
    if form.is_valid():
        with services.writing(member, "own") as writer:
            services.add_member(writer, form.cleaned_data["name"])
    return redirect("web:people", member.household_id)


@require_POST
@in_household
def person(request: HttpRequest, member: Member, member_id: UUID) -> HttpResponse:
    changes: dict[str, Any] = {}
    if name := request.POST.get("name"):
        changes["name"] = name
    if request.POST.get("role") in Role.values:
        changes["role"] = request.POST["role"]
    needs: services.Need = "own" if member_id != member.pk or "role" in changes else "look"
    try:
        with services.writing(member, needs) as writer:
            other = services.find_members(member.household, [member_id], "member")[0]
            services.update_member(writer, other, changes)
    except errors.LastOwner as error:
        messages.error(request, str(error.detail))
    return redirect("web:people", member.household_id)


@require_POST
@in_household
def remove_person(request: HttpRequest, member: Member, member_id: UUID) -> HttpResponse:
    try:
        with services.writing(member, "look" if member_id == member.pk else "own") as writer:
            other = services.find_members(member.household, [member_id], "member")[0]
            services.remove_member(writer, other)
    except errors.LastOwner as error:
        messages.error(request, str(error.detail))
        return redirect("web:people", member.household_id)
    if member_id == member.pk:
        return redirect("web:home")
    return redirect("web:people", member.household_id)


@require_POST
@in_household
def invite(request: HttpRequest, member: Member) -> HttpResponse:
    form = InviteForm(request.POST)
    if form.is_valid():
        with services.writing(member, "own") as writer:
            someone = form.cleaned_data["member"]
            target = (
                services.find_members(member.household, [someone], "member")[0] if someone else None
            )
            _invitation, secret = services.invite(writer, form.cleaned_data["role"], target)
        request.session["invitation_url"] = request.build_absolute_uri(
            reverse("web:invitation", args=[secret])
        )
    return redirect("web:people", member.household_id)


@require_POST
@in_household
def revoke(request: HttpRequest, member: Member, invitation_id: UUID) -> HttpResponse:
    services.check_role(member, "own")
    Invitation.objects.filter(household=member.household, pk=invitation_id).delete()
    return redirect("web:people", member.household_id)


# Accounts


def too_many_attempts(request: HttpRequest, error: limits.RateLimited) -> HttpResponse:
    response = render(request, "web/error.html", {"status": 429}, status=429)
    response["Retry-After"] = str(error.retry_after)
    return response


class LoginView(auth_views.LoginView):
    template_name = "web/login.html"
    redirect_authenticated_user = True
    authentication_form: type[AuthenticationForm] = AuthenticationForm
    extra_context = {"signup_open": settings.SIGNUP_OPEN}

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            limits.hit_login(request, request.POST.get("username", ""))
        except limits.RateLimited as error:
            return too_many_attempts(request, error)
        return super().post(request, *args, **kwargs)


def signup(request: HttpRequest) -> HttpResponse:
    token = request.GET.get("invitation", "")
    invitation = Invitation.usable(token) if token else None
    if not (settings.SIGNUP_OPEN or invitation):
        return render(request, "web/error.html", {"status": 403}, status=403)
    form = SignupForm(request.POST or None)
    if request.method == "POST":
        try:
            limits.hit(limits.SIGNUP, limits.client_address(request))
        except limits.RateLimited as error:
            return too_many_attempts(request, error)
        if form.is_valid():
            user = form.save()
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            if invitation:
                return accept(request, user, token)
            return redirect("web:home")
    return render(request, "web/signup.html", {"form": form, "invitation": invitation})


def accept(request: HttpRequest, user: User, token: str) -> HttpResponse:
    try:
        member = services.accept_invitation(user, token)
    except errors.DomainError as error:
        messages.error(request, str(error.detail))
        return redirect("web:home")
    return redirect("web:board", member.household_id)


def invitation(request: HttpRequest, token: str) -> HttpResponse:
    try:
        limits.hit(limits.INVITATION, limits.client_address(request))
    except limits.RateLimited as error:
        return too_many_attempts(request, error)
    if request.method == "POST" and isinstance(request.user, User):
        return accept(request, request.user, token)
    found = Invitation.usable(token)
    response = render(
        request,
        "web/invitation.html",
        {"invitation": found, "token": token},
        status=200 if found else 410,
    )
    response["Referrer-Policy"] = "no-referrer"  # the address is a secret
    return response


@login_required
@require_GET
def settings_page(request: HttpRequest) -> HttpResponse:
    context = {
        "devices": ApiToken.objects.filter(user=signed_in(request)),
        "themes": zip(THEMES, (_("Same as the device"), _("Dark"), _("Light")), strict=True),
        "text_sizes": zip(TEXT_SIZES, (_("Normal"), _("Large"), _("Very large")), strict=True),
        "household_id": request.COOKIES.get("household"),
    }
    return render(request, "web/settings.html", context)


@require_POST
def set_appearance(request: HttpRequest) -> HttpResponse:
    form = AppearanceForm(request.POST)
    response = redirect("web:settings")
    if form.is_valid():
        for name, value in form.cleaned_data.items():
            response.set_cookie(name, value, max_age=YEAR, secure=settings.HTTPS, samesite="Lax")
    return response


@login_required
@require_POST
def remove_device(request: HttpRequest, token_id: UUID) -> HttpResponse:
    ApiToken.objects.filter(pk=token_id, user=signed_in(request)).delete()
    return redirect("web:settings")


class PasswordView(auth_views.PasswordChangeView):
    template_name = "web/password.html"
    success_url = reverse_lazy("web:settings")

    def form_valid(self, form: PasswordChangeForm) -> HttpResponse:
        response = super().form_valid(form)
        # Whoever had the old password may have used it to connect a device.
        form.user.tokens.all().delete()
        messages.success(self.request, _("Password changed. Sign in again on your other devices."))
        return response
