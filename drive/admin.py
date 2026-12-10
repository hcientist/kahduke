from django.contrib import admin

from .models import DriveAccount, DriveFile


@admin.register(DriveAccount)
class DriveAccountAdmin(admin.ModelAdmin):
    list_display = ["user", "email", "connected_at"]
    readonly_fields = ["refresh_token", "access_token", "access_expires", "scopes"]


@admin.register(DriveFile)
class DriveFileAdmin(admin.ModelAdmin):
    list_display = ["kwiz", "owner", "name", "synced_at"]
