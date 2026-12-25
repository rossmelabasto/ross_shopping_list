from django.contrib import admin
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseServerError
from django.template.loader import render_to_string
from django.urls import include, path

from shopping.api.problems import problem_response

urlpatterns = [
    path("api/v1/", include(("shopping.api.urls", "api"))),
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
