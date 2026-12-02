from django.urls import path
from . import views

urlpatterns = [
    path("dashboards/", views.AnalyticsDashboardView.as_view()),
    path("etl/run/", views.AnalyticsEtlRunView.as_view()),
]
