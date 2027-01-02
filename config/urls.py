"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView
from users.views import StripeWebhookView
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
    SpectacularRedocView,
)

urlpatterns = [
    path("admin/", admin.site.urls),
    path(
        "api/stripe/webhook/",
        StripeWebhookView.as_view(),
        name="stripe-webhook",
    ),
    # Stable app-scoped API namespaces. Existing root routes below remain
    # available for clients that still use the original paths.
    path(
        "api/v1/materials/",
        include(("materials.urls", "materials"), namespace="materials"),
    ),
    path(
        "api/v1/users/",
        include(("users.urls", "users"), namespace="users"),
    ),
    path(
        "api/v1/habits/",
        include(("habits.urls", "habits"), namespace="habits"),
    ),
    path(
        "api/hobbit/",
        include(("habits.urls", "habits"), namespace="hobbit"),
    ),
    path(
        "api/academy/",
        include(("materials.urls", "materials"), namespace="academy"),
    ),
    path("api/", include("materials.urls")),
    path("api/", include("users.urls")),
    path("api/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("courses/", TemplateView.as_view(template_name="courses.html"), name="academy"),
    path("courses/<int:course_id>/", TemplateView.as_view(template_name="course_detail.html"), name="course-page"),
    path("lessons/<int:lesson_id>/edit/", TemplateView.as_view(template_name="lesson_editor.html"), name="lesson-editor-page"),
    path("lessons/<int:lesson_id>/", TemplateView.as_view(template_name="lesson.html"), name="lesson-page"),
    path("", TemplateView.as_view(template_name="index.html"), name="home"),
    # Documentation
    path(
        "api/schema/",
        SpectacularAPIView.as_view(),
        name="schema",
    ),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
    path(
        "api/redoc/",
        SpectacularRedocView.as_view(url_name="schema"),
        name="redoc",
    ),
    path("api/", include("habits.urls")),
]
