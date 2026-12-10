from . import google


def drive(request):
    return {"google_drive_enabled": google.enabled()}
