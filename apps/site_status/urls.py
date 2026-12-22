"""URL configuration for the status page."""

from django.urls import path

from apps.site_status import views

app_name = "site_status"

urlpatterns = [
    path("", views.status, name="status"),
    path("note/", views.save_note, name="save_note"),
    path("your-data/", views.your_data, name="your_data"),
]
