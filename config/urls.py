from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotFound,
    HttpResponseServerError,
)
from django.template.loader import render_to_string
from django.urls import include, path

from shopping.api.problems import problem_response


def admin_login(request: HttpRequest) -> HttpResponse:
    """The admin has its own sign-in page, without a limit of attempts. This one has it."""
    if request.user.is_authenticated:
        raise Http404
    return redirect_to_login(request.GET.get("next", "/admin/"))


urlpatterns = [
    path("api/v1/", include(("shopping.api.urls", "api"))),
    path("admin/login/", admin_login),
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("", include("web.urls")),
]


def handler404(request: HttpRequest, exception: Exception) -> HttpResponse:
    if request.path.startswith("/api/"):
        return problem_response(request, 404, "not_found", "There is nothing at this address.")
    return HttpResponseNotFound(render_to_string("web/error.html", {"status": 404}, request))


def handler500(request: HttpRequest) -> HttpResponse:
    if request.path.startswith("/api/"):
        return problem_response(request, 500, "internal", "Something failed on our side.")
    # Without the request: whatever broke could be in a context processor.
    return HttpResponseServerError(render_to_string("web/error.html", {"status": 500}))
