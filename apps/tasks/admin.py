from django.contrib import admin

from .models import Task


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "employee", "due_date", "status", "recurrence", "location")
    list_filter = ("status", "recurrence", "proof", "nag_until_done", "location")
    search_fields = ("title", "employee__name")
    date_hierarchy = "due_date"
