from django.conf import settings
from django.http import HttpRequest

THEMES = ("auto", "dark", "light")
TEXT_SIZES = ("normal", "large", "extra")


def appearance(request: HttpRequest) -> dict[str, str]:
    """Kept in cookies because they belong to the screen, not to the account."""
    theme = request.COOKIES.get("theme", "auto")
    size = request.COOKIES.get("text_size", "normal")
    return {
        "theme": theme if theme in THEMES else "auto",
        "text_size": size if size in TEXT_SIZES else "normal",
        "brand_css_url": settings.BRAND_CSS_URL,
    }
