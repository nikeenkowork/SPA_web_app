from django.contrib import admin

from .models import CoursePurchase


@admin.register(CoursePurchase)
class CoursePurchaseAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "course",
        "status",
        "payment",
        "granted_by",
        "purchased_at",
    )
    list_filter = ("status",)
    search_fields = ("user__email", "course__name")
    readonly_fields = ("purchased_at",)

    def save_model(self, request, obj, form, change):
        if not obj.payment_id and not obj.granted_by_id:
            obj.granted_by = request.user
        super().save_model(request, obj, form, change)
