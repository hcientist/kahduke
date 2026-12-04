from django.apps import AppConfig


class SolidConfig(AppConfig):
    name = "solid"
    verbose_name = "Solid pods"

    def ready(self):
        from . import signals  # noqa: F401
