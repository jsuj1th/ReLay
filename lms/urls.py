from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from apps.messaging.simulator import sms_simulator
from apps.dashboard.views import public_schedule
from apps.tasks.views import task_page

urlpatterns = [
    path("admin/", admin.site.urls),
    path("dashboard/", include("apps.dashboard.urls")),
    path("webhooks/", include("apps.messaging.urls")),
    path("sms-simulator/", sms_simulator, name="sms_simulator"),
    path("health/", include("apps.dashboard.health_urls")),
    path("schedule/<str:token>/", public_schedule, name="public_schedule"),
    path("task/<str:token>/", task_page, name="task_page"),
    path("", RedirectView.as_view(url="/dashboard/", permanent=False)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
