from django.urls import include, path

from apps.api.urls import urls as api_urls

urlpatterns = [
    path("api/v1/", api_urls),
    path("", include("apps.web.urls")),
]
