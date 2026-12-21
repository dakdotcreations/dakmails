from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include

from scaffold.appsConfig import getAppUrls
from scaffold.registrar import registrar

from accounts.views import accounts_router
from mailer.api import api
from mailer.views import router
from django.http import HttpResponse

registrar.include_many(
    accounts_router,
    router,
)

urlpatterns = [
    path("api/v1/", api.urls),
    path("healthz", lambda request: HttpResponse("ok")),
    path('admin/', admin.site.urls),
    path('accounts/', include('allauth.urls')),
    path("accounts/mfa/", include("allauth.mfa.urls")),
    path("", include(registrar.get_patterns())),
]

urlpatterns += getAppUrls()
if settings.DEBUG:
    from debug_toolbar.toolbar import debug_toolbar_urls
    urlpatterns += debug_toolbar_urls()

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
