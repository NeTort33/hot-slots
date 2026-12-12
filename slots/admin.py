from django.contrib import admin

from .models import Booking, Business, Category, Notification, Service, Slot


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "status", "max_discount")
    list_filter = ("status",)
    search_fields = ("name",)
    actions = ("approve",)

    @admin.action(description="Одобрить выбранные организации", permissions=["change"])
    def approve(self, request, queryset):
        count = queryset.update(status=Business.Status.APPROVED)
        self.message_user(request, f"Одобрено организаций: {count}")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("kind", "status", "attempts", "next_attempt_at", "error")
    list_filter = ("kind", "status")
    readonly_fields = ("slot", "recipient", "kind", "status", "attempts", "next_attempt_at", "error")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register([Category, Service, Slot, Booking])
