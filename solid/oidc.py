"""Solid-OIDC and the pod calls KahDuke makes.

Signing in: the user names their pod provider (or their WebID, which names
it). KahDuke identifies itself with a Client ID Document it publishes
(https://solidproject.org/TR/oidc#clientids-document), or by dynamic
registration where that can't work (a dev server on http). The login uses
PKCE, and tokens are DPoP-bound: every request carries a fresh proof signed
by a key pair KahDuke keeps for that user, so a leaked access token is
useless on its own.

The id_token's WebID is trusted only if that WebID's profile names the
issuer as its solid:oidcIssuer; otherwise any OpenID provider could claim
anyone's WebID.
"""

import base64
import hashlib
import json
import secrets
import time
import uuid
from urllib.parse import urldefrag, urlencode, urljoin, urlsplit

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import FOAF

SOLID = Namespace("http://www.w3.org/ns/solid/terms#")
PIM = Namespace("http://www.w3.org/ns/pim/space#")
LDP = Namespace("http://www.w3.org/ns/ldp#")
VCARD = Namespace("http://www.w3.org/2006/vcard/ns#")
DCTERMS = Namespace("http://purl.org/dc/terms/")
SCOPE = "openid webid offline_access"
TIMEOUT = 20
FOLDER = "kahduke/"


class SolidError(Exception):
    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message)


def _get(url, **kwargs):
    try:
        return requests.get(url, timeout=TIMEOUT, **kwargs)
    except requests.RequestException as e:
        raise SolidError(f"Couldn't reach {urlsplit(url).netloc}: {e}") from e


def _same_issuer(a, b):
    return a.rstrip("/") == b.rstrip("/")


# --- WebID profiles ------------------------------------------------------


class Profile:
    """What KahDuke reads from a WebID profile document."""

    def __init__(self, webid, graph):
        self.webid = webid
        me = URIRef(webid)
        self.issuers = [str(o) for o in graph.objects(me, SOLID.oidcIssuer)]
        self.storage = [str(o) for o in graph.objects(me, PIM.storage)]
        names = list(graph.objects(me, FOAF.name)) + list(graph.objects(me, VCARD.fn))
        self.name = str(names[0]) if names else ""


def profile(webid):
    if not webid.startswith("https://") and not webid.startswith("http://"):
        raise SolidError(
            "A WebID is a web address, like https://pod.example/me/profile/card#me."
        )
    document, _ = urldefrag(webid)
    response = _get(document, headers={"Accept": "text/turtle"})
    if response.status_code != 200:
        raise SolidError(f"Couldn't read the WebID profile at {document}.")
    graph = Graph()
    try:
        graph.parse(data=response.text, format="turtle", publicID=document)
    except Exception as e:
        raise SolidError(f"The WebID profile at {document} isn't valid Turtle.") from e
    return Profile(webid, graph)


def find_issuer(text):
    """The OpenID provider for what the user typed: a WebID or a provider."""
    text = text.strip()
    if not text:
        raise SolidError("Enter your pod provider or your WebID.")
    if "://" not in text:
        text = f"https://{text}"
    if "#" in text or "/profile/" in text:
        found = profile(text).issuers
        if not found:
            raise SolidError(
                "That WebID profile doesn't name a Solid identity provider."
            )
        return found[0]
    return text


def discover(issuer):
    url = urljoin(issuer.rstrip("/") + "/", ".well-known/openid-configuration")
    response = _get(url)
    try:
        config = response.json()
    except ValueError:
        config = None
    if (
        response.status_code != 200
        or not config
        or "authorization_endpoint" not in config
    ):
        raise SolidError(f"{issuer} doesn't look like a Solid identity provider.")
    return config


# --- DPoP ----------------------------------------------------------------


def new_key():
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def dpop_proof(key_pem, method, url, access_token=None, nonce=None):
    key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    claims = {
        "htm": method,
        "htu": url.split("?")[0].split("#")[0],
        "iat": int(time.time()),
        "jti": str(uuid.uuid4()),
    }
    if access_token:
        claims["ath"] = _b64(hashlib.sha256(access_token.encode()).digest())
    if nonce:
        claims["nonce"] = nonce
    return jwt.encode(
        claims, key, algorithm="ES256", headers={"typ": "dpop+jwt", "jwk": public}
    )


def _with_dpop(method, url, key_pem, access_token=None, headers=None, **kwargs):
    """Send a request with a DPoP proof. If the server answers that it wants
    a nonce in the proof, send it once more with that nonce."""
    nonce = None
    for attempt in range(2):
        sent = dict(headers or {})
        sent["DPoP"] = dpop_proof(key_pem, method, url, access_token, nonce)
        if access_token:
            sent["Authorization"] = f"DPoP {access_token}"
        try:
            response = requests.request(
                method, url, headers=sent, timeout=TIMEOUT, **kwargs
            )
        except requests.RequestException as e:
            raise SolidError(f"Couldn't reach {urlsplit(url).netloc}: {e}") from e
        wanted = response.headers.get("DPoP-Nonce")
        if attempt == 0 and response.status_code in (400, 401) and wanted:
            nonce = wanted
            continue
        return response
    return response


# --- the authorization code flow -------------------------------------------


def register(config, redirect_uri):
    """Dynamic client registration, for when a Client ID Document can't be
    fetched (KahDuke running on http, say). Returns (client_id, secret)."""
    endpoint = config.get("registration_endpoint")
    if not endpoint:
        raise SolidError("That identity provider doesn't accept new apps.")
    try:
        response = requests.post(
            endpoint,
            json={
                "client_name": "KahDuke",
                "application_type": "web",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": SCOPE,
                "token_endpoint_auth_method": "client_secret_basic",
            },
            timeout=TIMEOUT,
        )
    except requests.RequestException as e:
        raise SolidError(f"Couldn't register with the identity provider: {e}") from e
    if response.status_code not in (200, 201):
        raise SolidError("The identity provider wouldn't register KahDuke.")
    body = response.json()
    return body["client_id"], body.get("client_secret", "")


def start(config, client_id, redirect_uri):
    """The authorization URL, and the secrets the callback will need."""
    verifier = secrets.token_urlsafe(48)
    flow = {
        "state": secrets.token_urlsafe(24),
        "nonce": secrets.token_urlsafe(24),
        "verifier": verifier,
    }
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
        # Providers only hand out refresh tokens (offline_access) after an
        # explicit consent.
        "prompt": "consent",
    }
    return f"{config['authorization_endpoint']}?{urlencode(params)}", flow


def _token_request(config, key_pem, client_id, client_secret, data):
    endpoint = config["token_endpoint"]
    auth = None
    if client_secret:
        auth = (client_id, client_secret)
    else:
        data = data | {"client_id": client_id}
    response = _with_dpop("POST", endpoint, key_pem, data=data, auth=auth)
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code != 200:
        if body.get("error") == "invalid_grant":
            raise SolidError(
                "Your pod provider no longer accepts KahDuke's sign-in. "
                "Sign in with Solid again.",
                status=401,
            )
        raise SolidError(
            "The identity provider refused: "
            f"{body.get('error_description') or body.get('error') or response.status_code}",
            status=response.status_code,
        )
    if body.get("token_type", "").lower() != "dpop":
        raise SolidError("The identity provider didn't issue a DPoP-bound token.")
    return body


def exchange(config, key_pem, client_id, client_secret, code, redirect_uri, flow):
    """Trade the code for tokens, and prove who signed in.

    Returns (tokens, claims, profile). Raises SolidError unless the id_token
    is good and the WebID's profile vouches for this issuer.
    """
    tokens = _token_request(
        config,
        key_pem,
        client_id,
        client_secret,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": flow["verifier"],
        },
    )
    try:
        signing_key = jwt.PyJWKClient(config["jwks_uri"]).get_signing_key_from_jwt(
            tokens["id_token"]
        )
        claims = jwt.decode(
            tokens["id_token"],
            signing_key.key,
            algorithms=["ES256", "ES384", "RS256", "PS256", "EdDSA"],
            audience=client_id,
            issuer=config["issuer"],
            leeway=60,
        )
    except (KeyError, jwt.PyJWTError) as e:
        raise SolidError(f"The sign-in token didn't check out: {e}") from e
    if claims.get("nonce") != flow["nonce"]:
        raise SolidError("The sign-in token wasn't issued for this sign-in.")
    webid = claims.get("webid") or claims.get("sub", "")
    if not webid.startswith("http"):
        raise SolidError("The identity provider didn't say which WebID signed in.")
    found = profile(webid)
    if not any(_same_issuer(i, config["issuer"]) for i in found.issuers):
        raise SolidError(
            f"{webid} doesn't name {config['issuer']} as its identity provider."
        )
    return tokens, claims, found


def refresh(config, key_pem, client_id, client_secret, refresh_token):
    return _token_request(
        config,
        key_pem,
        client_id,
        client_secret,
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
    )


# --- pod resources ---------------------------------------------------------


def _check(response, url):
    if response.status_code in (401, 403):
        raise SolidError(
            f"Your pod won't let KahDuke {'read' if response.request.method == 'GET' else 'write'} "
            f"{url}. Check the folder's sharing settings.",
            status=response.status_code,
        )
    if response.status_code == 404:
        raise SolidError(f"{url} isn't in your pod any more.", status=404)
    if response.status_code == 412:
        raise SolidError(
            "That file changed in your pod since KahDuke last synced it. "
            "Pull it first, or save to a new file.",
            status=412,
        )
    if response.status_code >= 400:
        raise SolidError(
            f"Your pod answered {response.status_code} for {url}.",
            status=response.status_code,
        )
    return response


def list_markdown(key_pem, token, folder):
    """[(url, name, modified)] for the .md files in a pod folder."""
    response = _with_dpop(
        "GET", folder, key_pem, token, headers={"Accept": "text/turtle"}
    )
    if response.status_code == 404:
        return []
    _check(response, folder)
    graph = Graph()
    graph.parse(data=response.text, format="turtle", publicID=folder)
    files = []
    for item in graph.objects(URIRef(folder), LDP.contains):
        url = str(item)
        if url.endswith("/") or not url.lower().endswith(".md"):
            continue
        modified = graph.value(item, DCTERMS.modified)
        name = url.rstrip("/").rsplit("/", 1)[-1]
        files.append((url, name, str(modified) if modified else ""))
    return sorted(files, key=lambda f: f[1].lower())


def read(key_pem, token, url):
    """(text, etag)"""
    response = _check(
        _with_dpop("GET", url, key_pem, token, headers={"Accept": "text/markdown"}),
        url,
    )
    return response.content.decode("utf-8-sig"), response.headers.get("ETag", "")


def write(key_pem, token, url, text, etag="", create=False):
    """PUT a Markdown file; refuses to overwrite one that changed. Returns
    its new ETag."""
    headers = {"Content-Type": "text/markdown"}
    if create:
        headers["If-None-Match"] = "*"
    elif etag:
        headers["If-Match"] = etag
    response = _with_dpop(
        "PUT", url, key_pem, token, headers=headers, data=text.encode()
    )
    _check(response, url)
    if etag := response.headers.get("ETag"):
        return etag
    head = _with_dpop("HEAD", url, key_pem, token)
    return head.headers.get("ETag", "")
