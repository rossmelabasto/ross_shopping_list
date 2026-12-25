"""Every error is a problem document (RFC 9457) with a stable `code`."""

from collections.abc import Iterator
from http import HTTPStatus
from typing import Any

from django.http import Http404, HttpRequest, JsonResponse
from django.utils.translation import gettext as _
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.views import set_rollback

from accounts.limits import RateLimited
from shopping.errors import DomainError

CONTENT_TYPE = "application/problem+json"


class FieldErrorSerializer(serializers.Serializer[Any]):
    field = serializers.CharField()
    detail = serializers.CharField()


class ProblemSerializer(serializers.Serializer[Any]):
    type = serializers.CharField(default="about:blank")
    title = serializers.CharField()
    status = serializers.IntegerField()
    code = serializers.CharField()
    detail = serializers.CharField()
    errors = FieldErrorSerializer(many=True, required=False)  # type: ignore[assignment]


class PreconditionRequired(exceptions.APIException):
    status_code = 428
    default_code = "precondition_required"
    default_detail = "Send If-Match with the ETag you have, or If-Match: * to skip the check."


def problem(
    status: int, code: str, detail: str, errors: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "code": code,
        "detail": detail,
    }
    return body | ({"errors": errors} if errors else {})


def _flatten(detail: Any, path: str = "") -> Iterator[dict[str, str]]:
    if isinstance(detail, dict):
        for name, value in detail.items():
            yield from _flatten(value, f"{path}.{name}" if path else str(name))
    elif isinstance(detail, list):
        for index, value in enumerate(detail):
            nested = isinstance(value, dict | list)
            yield from _flatten(value, f"{path}.{index}" if nested else path)
    else:
        yield {"field": path.removesuffix(".non_field_errors"), "detail": str(detail)}


def exception_handler(error: Exception, context: dict[str, Any]) -> Response | None:
    headers: dict[str, str] = {}
    match error:
        case DomainError():
            fields = [{"field": error.field, "detail": str(error.detail)}] if error.field else None
            body = problem(error.status, error.code, str(error.detail), fields)
        case RateLimited():
            headers["Retry-After"] = str(error.retry_after)
            body = problem(429, "rate_limited", _("Too many attempts. Try again later."))
        case exceptions.ValidationError():
            body = problem(
                400, "invalid", _("The request is not valid."), list(_flatten(error.detail))
            )
        case Http404():
            body = problem(404, "not_found", _("It does not exist."))
        case exceptions.APIException():
            if header := getattr(error, "auth_header", None):
                headers["WWW-Authenticate"] = header
            code = error.get_codes()
            body = problem(
                error.status_code, code if isinstance(code, str) else "error", str(error.detail)
            )
        case _:
            return None
    set_rollback()
    return Response(body, body["status"], headers=headers, content_type=CONTENT_TYPE)


def problem_response(request: HttpRequest, status: int, code: str, detail: str) -> JsonResponse:
    return JsonResponse(problem(status, code, detail), status=status, content_type=CONTENT_TYPE)
