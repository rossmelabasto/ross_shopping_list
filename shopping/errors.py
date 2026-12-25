from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _


class DomainError(Exception):
    status = 400
    code = "invalid"
    detail: str | Promise = _("The request is not valid.")

    def __init__(self, detail: str | Promise | None = None, field: str | None = None) -> None:
        self.detail = detail or self.detail
        self.field = field
        super().__init__(str(self.detail))


class Invalid(DomainError):
    pass


class WrongCredentials(DomainError):
    status = 401
    code = "wrong_credentials"
    detail = _("Wrong username or password.")


class NotAllowed(DomainError):
    status = 403
    code = "not_allowed"
    detail = _("Your role in this household does not allow this.")


class NotFound(DomainError):
    status = 404
    code = "not_found"
    detail = _("It does not exist in this household.")


class IdTaken(DomainError):
    status = 409
    code = "id_taken"
    detail = _("That id is already in use. Generate another one.")


class LastOwner(DomainError):
    status = 409
    code = "last_owner"
    detail = _("A household needs at least one owner.")


class AlreadyMember(DomainError):
    status = 409
    code = "already_member"
    detail = _("You already belong to this household.")


class Deleted(DomainError):
    status = 410
    code = "deleted"
    detail = _("Someone deleted it.")


class InvitationExpired(DomainError):
    status = 410
    code = "invitation_expired"
    detail = _("This invitation was already used or has expired. Ask for a new one.")


class CursorExpired(DomainError):
    status = 410
    code = "cursor_expired"
    detail = _("The cursor is too old. Read everything again, without a cursor.")


class StaleVersion(DomainError):
    status = 412
    code = "stale_version"
    detail = _("Someone changed it first. Read it again and repeat your change.")
