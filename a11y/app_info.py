"""Print the demo kwiz's ID as JSON, for the accessibility scan.

    .venv/bin/python a11y/app_info.py

The accessibility action passes this to the setup and game modules as
`app`, so they can open the kwiz `manage.py seed_demo` creates without going
by its title. Run it against the same database the server uses, after
seed_demo.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kahduke_config.settings")

import django

django.setup()

from kwizzes.management.commands.seed_demo import DEMO_TITLE
from kwizzes.models import Kwiz

# Remixes made without signing in also have no owner and the same title.
demo = Kwiz.objects.filter(
    title=DEMO_TITLE,
    owner=None,
    remixed_from=None,
    visibility=Kwiz.Visibility.PUBLIC,
).first()
json.dump({"demo_kwiz": demo.pk if demo else None}, sys.stdout)
print()
