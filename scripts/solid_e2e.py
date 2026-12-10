# End-to-end check of Solid sign-in and pod sync against a real Community
# Solid Server. Not part of the test suite; run by hand:
#
#   docker run -d --name css-e2e solidproject/community-server:7 \
#       -b http://localhost:3000/ -c @css:config/default.json
#   docker run --rm --network container:css-e2e -v "$PWD":/app -w /app \
#       -e AUTOBAHN_USE_NVX=0 ghcr.io/astral-sh/uv:python3.15-trixie-slim \
#       sh -c 'uv sync && uv run python manage.py shell < scripts/solid_e2e.py'
#   docker rm -f css-e2e
#
# CSS must run as localhost: its token verifier rejects http issuers and
# WebIDs anywhere else. KahDuke shares its network namespace to reach it.
from urllib.parse import urlparse

import requests
from django.test import Client
from django.test.utils import setup_test_environment

setup_test_environment()
from django.db import connection

old = connection.creation.create_test_db(verbosity=0)
try:
    from allauth.socialaccount.models import SocialAccount

    from accounts.models import User
    from kwizzes.models import Kwiz
    from solid.models import PodFile, SolidAccount

    CSS = "http://localhost:3000/"
    pod = requests.Session()

    # A CSS account with a password and a pod.
    r = pod.post(CSS + ".account/account/")
    r.raise_for_status()
    auth = r.json()["authorization"]
    headers = {"Authorization": f"CSS-Account-Token {auth}"}
    controls = pod.get(CSS + ".account/", headers=headers).json()["controls"]
    pod.post(
        controls["password"]["create"],
        headers=headers,
        json={"email": "ada@example.com", "password": "pw-ada-123"},
    ).raise_for_status()
    r = pod.post(controls["account"]["pod"], headers=headers, json={"name": "ada"})
    r.raise_for_status()
    webid = r.json()["webId"]
    print("pod webid:", webid)

    # 1. KahDuke: start "Sign in with Solid".
    c = Client()
    r = c.post("/accounts/solid/login/", {"provider": "http://localhost:3000/"})
    assert r.status_code == 302, r.content[:500]
    auth_url = r["Location"]
    print("authorize:", auth_url.split("?")[0])

    # 2. At the pod provider: log in with the password, pick the WebID, consent.
    browser = requests.Session()
    r = browser.get(auth_url, allow_redirects=True)
    controls = browser.get(
        CSS + ".account/", headers={"Accept": "application/json"}
    ).json()["controls"]
    r = browser.post(
        controls["password"]["login"],
        json={"email": "ada@example.com", "password": "pw-ada-123", "remember": True},
    )
    r.raise_for_status()
    controls = browser.get(CSS + ".account/").json()["controls"]
    r = browser.post(controls["oidc"]["webId"], json={"webId": webid, "remember": True})
    r.raise_for_status()
    location = r.json()["location"]
    callback = None
    for _ in range(10):
        r = browser.get(location, allow_redirects=False)
        if r.status_code in (301, 302, 303):
            location = r.headers["Location"]
            if "testserver" in location:
                callback = location
                break
            continue
        if "/.account/oidc/consent/" in r.url or r.status_code == 200:
            controls = browser.get(CSS + ".account/").json()["controls"]
            r = browser.post(controls["oidc"]["consent"], json={"remember": True})
            r.raise_for_status()
            location = r.json()["location"]
            continue
    assert callback, location
    print("callback:", callback.split("?")[0])

    # 3. Back at KahDuke: the callback. No email from Solid, so signup asks.
    q = urlparse(callback)
    r = c.get(q.path + "?" + q.query)
    print("callback ->", r.status_code, r.get("Location"))
    if r.get("Location", "").endswith("/accounts/3rdparty/signup/"):
        r = c.post(
            "/accounts/3rdparty/signup/",
            {"email": "ada@example.com", "username": "ada"},
        )
        print("signup ->", r.status_code, r.get("Location"))
    user = User.objects.get()
    print("user:", user.username, user.email, "|", SocialAccount.objects.get().uid)
    account = SolidAccount.objects.get()
    print("storage:", account.storage, "folder:", account.folder)

    # 4. Save a kwiz to the pod, edit the file there, pull, push, conflict.
    kwiz = Kwiz.objects.create(owner=user, title="Pod kwiz")
    from kwizzes.models import AnswerChoice, Kwestion, KwizKwestion

    k = Kwestion.objects.create(owner=user, prompt="Is this in a pod?")
    AnswerChoice.objects.create(kwestion=k, position=0, body="Yes", correctness=1)
    AnswerChoice.objects.create(kwestion=k, position=1, body="No", correctness=0)
    KwizKwestion.objects.create(kwiz=kwiz, kwestion=k, position=0)
    from solid import sync as _sync

    try:
        _sync.push_new(account, kwiz)
    except Exception as e:
        print("push_new error:", repr(e), getattr(e, "status", None))
        import solid.oidc as o

        tok = account.token()
        rr = o._with_dpop(
            "PUT",
            account.folder + "x.md",
            account.key,
            tok,
            headers={"Content-Type": "text/markdown", "If-None-Match": "*"},
            data=b"# x",
        )
        print(rr.status_code, rr.headers, rr.text[:500])
        raise
    link = PodFile.objects.get()
    print("saved:", link.url, "etag:", link.etag)
    home = c.get("/pod/").content.decode()
    assert "pod-kwiz.md" in home, home[:2000]

    from solid import oidc

    text, etag = oidc.read(account.key, account.token(), link.url)
    print("pod file starts:", text.splitlines()[5:7])
    oidc.write(
        account.key,
        account.token(),
        link.url,
        text.replace("Is this in a pod?", "Is this really in a pod?"),
        etag,
    )
    r = c.post(f"/pod/linked/{link.pk}/push/", follow=True)
    print("push over a changed file:", "changed in your pod" in r.content.decode())
    c.post(f"/pod/linked/{link.pk}/pull/")
    kwiz.refresh_from_db()
    print("pulled prompt:", kwiz.slots.get().kwestion.prompt)
    kwiz.title = "Pod kwiz, edited"
    kwiz.save()
    r = c.post(f"/pod/linked/{link.pk}/push/", follow=True)
    text, _ = oidc.read(account.key, account.token(), link.url)
    print("after push has new title:", "# Pod kwiz, edited" in text)

    # 5. Import a second file written straight into the pod.
    second = account.folder + "second.md"
    oidc.write(
        account.key,
        account.token(),
        second,
        "# Second\n\n## Q\n- [x] a\n- [ ] b\n",
        create=True,
    )
    r = c.post("/pod/import/", {"url": second})
    print(
        "imported:",
        list(Kwiz.objects.filter(owner=user).values_list("title", flat=True)),
    )

    # 6. Token refresh.
    from django.utils import timezone

    account.access_expires = timezone.now()
    account.save()
    account.token()
    print("refreshed ok; expires", account.access_expires)

    # 7. Sign in again later, from a fresh browser: the same KahDuke user.
    from urllib.parse import urljoin

    c.logout()
    r = c.post("/accounts/solid/login/", {"provider": "http://localhost:3000/"})
    browser = requests.Session()
    browser.get(r["Location"])
    controls = browser.get(CSS + ".account/").json()["controls"]
    browser.post(
        controls["password"]["login"],
        json={"email": "ada@example.com", "password": "pw-ada-123"},
    ).raise_for_status()
    controls = browser.get(CSS + ".account/").json()["controls"]
    location = browser.post(controls["oidc"]["webId"], json={"webId": webid}).json()[
        "location"
    ]
    for _ in range(10):
        if location.startswith("http://testserver"):
            break
        r2 = browser.get(location, allow_redirects=False)
        if r2.status_code in (301, 302, 303):
            location = urljoin(location, r2.headers["Location"])
            continue
        controls = browser.get(CSS + ".account/").json()["controls"]
        location = browser.post(controls["oidc"]["consent"], json={}).json()["location"]
    q = urlparse(location)
    r = c.get(q.path + "?" + q.query)
    print(
        "second sign-in ->",
        r.status_code,
        r.get("Location"),
        "users:",
        User.objects.count(),
        "accounts:",
        SolidAccount.objects.count(),
        "logged in:",
        "_auth_user_id" in c.session,
    )
    print("E2E OK")
finally:
    connection.creation.destroy_test_db(old, verbosity=0)
