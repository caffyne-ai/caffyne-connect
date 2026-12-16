"""A person's sign-in for Caffyne on this site. Caffyne acts as a person here only with a token this site gave them."""

import base64
import hashlib
import json
import secrets
import time

import frappe
from caffyne_connect.refusing import NotAllowed, SignInRefused, refuse

from caffyne_connect import timed
from caffyne_connect.grants import header

SCOPE = "caffyne"
SECONDS = 900
# Caffyne's OAuth client's name and client_id, the same on every site.
TITLE = "Caffyne"
CLIENT_ID = "caffyne"
TABLE = "__caffyne_tokens"
TOKEN_PATH = "/api/method/frappe.integrations.oauth2.get_token"
# Where the site sends a person back after signing in, under Caffyne's address.
REDIRECT = "/site-signed-in"
# How long a proof is good for, either side of now.
PROOF_SKEW = 60
PROOF_KEPT = 300
# How long the session behind a code is remembered for the code's exchange.
CODE_SECONDS = 600
# How many codes one user's sessions may ask for in a minute.
PER_MINUTE = 30
ACTOR_MOST = 200

SESSION_REVOKED = "https://schemas.openid.net/secevent/caep/event-type/session-revoked"
CREDENTIAL_CHANGE = "https://schemas.openid.net/secevent/caep/event-type/credential-change"


class NoToken(frappe.PermissionError):
	"""A call for a person with no good token of theirs: refused before anything runs. facts: {why}, a code."""

	refused_for = "token"

	def __init__(self, why):
		super().__init__(why)
		self.facts = {"why": why}


def b64url(data):
	"""Bytes as unpadded base64url."""
	return base64.urlsafe_b64encode(data).decode().rstrip("=")


def hashed(token):
	return hashlib.sha256(str(token or "").encode()).hexdigest()


# ---- the client ------------------------------------------------------------------------------


def client():
	"""Caffyne's OAuth Client's client_id here, "" when none; kept in the request."""
	cached = frappe.local.flags.get("caffyne_client")
	if cached is None:
		cached = CLIENT_ID if frappe.db.exists("OAuth Client", CLIENT_ID) else ""
		frappe.local.flags.caffyne_client = cached
	return cached


def redirect_uri():
	from caffyne_connect import settings

	shell = settings.shell()
	return f"{shell.rstrip('/')}{REDIRECT}" if shell else ""


def ensure_client():
	"""Makes or updates Caffyne's sign-in client."""
	back = redirect_uri()
	if not back:
		return ""
	name = client()
	doc = frappe.get_doc("OAuth Client", name) if name else frappe.new_doc("OAuth Client")
	doc.app_name = TITLE
	doc.scopes = SCOPE
	doc.redirect_uris = back
	doc.default_redirect_uri = back
	doc.skip_authorization = 1
	doc.grant_type = "Authorization Code"
	doc.response_type = "Code"
	if doc.meta.has_field("token_endpoint_auth_method"):
		doc.token_endpoint_auth_method = "None"
	doc.save(ignore_permissions=True) if name else doc.insert(ignore_permissions=True, set_name=CLIENT_ID)
	frappe.local.flags.caffyne_client = None
	return doc.name


def drop_client(why="disconnected"):
	"""The connection ended: every Caffyne token revoked, Caffyne told, and the client removed."""
	name = client()
	if not name:
		return
	people = frappe.get_all("OAuth Bearer Token", filters={"client": name, "status": "Active"}, pluck="user", distinct=True)
	frappe.db.set_value("OAuth Bearer Token", {"client": name}, "status", "Revoked")
	_ready()
	frappe.db.sql(f"update `{TABLE}` set revoked = 1")
	for user in people:
		_tell(user, CREDENTIAL_CHANGE, why)
	frappe.delete_doc("OAuth Client", name, ignore_permissions=True, force=True)
	frappe.local.flags.caffyne_client = None


# ---- signing in with Caffyne, on a site Caffyne made ---------------------------------------

# On a site Caffyne made, people may sign in with Caffyne.
SIGNED_IN_PATH = "/api/method/caffyne_connect.tokens.signed_in_with_caffyne"
SIGN_IN_SECONDS = 600


def _back(given):
	back = str(given or "/app")
	return back if back.startswith("/") and not back.startswith("//") else "/app"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def sign_in_with_caffyne(**kwargs):
	"""Begins signing in with Caffyne. On a site Caffyne did not make, or for someone already signed in: the site's own
	login page, or where they were going."""
	from urllib.parse import urlencode

	from caffyne_connect import settings
	from caffyne_connect.api import fingerprint

	back = _back(frappe.form_dict.get("redirect-to"))
	frappe.local.response["type"] = "redirect"
	if frappe.session.user != "Guest":
		frappe.local.response["location"] = back
		return
	if not settings.made() or not settings.site_key():
		frappe.local.response["location"] = "/login"
		return
	state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
	timed.keep("caffyne-sign-in:" + hashed(state), json.dumps({"nonce": nonce, "back": back}), SIGN_IN_SECONDS)
	asked = {"client_id": fingerprint(settings.site_key()), "redirect_uri": frappe.utils.get_url(SIGNED_IN_PATH), "response_type": "id_token",
		"response_mode": "form_post", "scope": "openid email", "state": state, "nonce": nonce}  # fmt: skip
	frappe.local.response["location"] = f"{settings.shell().rstrip('/')}/site-sign-in-with-caffyne?{urlencode(asked)}"


@frappe.whitelist(allow_guest=True, methods=["POST"])
def signed_in_with_caffyne(id_token="", state="", error="", **kwargs):
	"""Signs the person in from Caffyne's answer; any fault sends them to the site's own login page."""
	try:
		_signed_in_with_caffyne(id_token, state, error)
	except Exception:
		frappe.logger("caffyne_connect").exception("A sign-in with Caffyne failed")
		frappe.log_error(title="Caffyne: a sign-in with Caffyne failed")
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = "/login"


def _signed_in_with_caffyne(id_token, state, error):
	import jwt

	from caffyne_connect import calls, settings
	from caffyne_connect.api import fingerprint, works_here

	frappe.local.response["type"] = "redirect"
	key = "caffyne-sign-in:" + hashed(str(state or ""))
	kept = frappe.cache().get_value(key)
	frappe.cache().delete_value(key)
	begun = json.loads(kept) if isinstance(kept, str) and kept else None
	refused = "/login"

	def no(why):
		calls.refused(f"sign in with Caffyne: {why}")
		frappe.local.response["location"] = refused

	if error or not begun or not settings.made() or not settings.site_key():
		return no(error or ("no such sign-in" if not begun else "not a site Caffyne made"))
	said = None
	for _generation, secret in settings.accepted("oidc"):
		try:
			said = jwt.decode(str(id_token or ""), secret, algorithms=["HS256"], audience=fingerprint(settings.site_key()), issuer=settings.shell().rstrip("/"),
				options={"require": ["exp", "iat", "aud", "iss", "nonce", "email"]}, leeway=SKEW_SECONDS)  # fmt: skip
			break
		except jwt.PyJWTError:
			continue
	email = str((said or {}).get("email") or "").strip().lower()
	if not said:
		return no("an ID token that does not verify")
	if said.get("nonce") != begun["nonce"] or said.get("email_verified") is not True or time.time() - float(said["iat"]) > 120:
		return no("an ID token for another sign-in, unverified or old")
	user = frappe.db.get_value("User", {"name": email, "enabled": 1, "user_type": "System User"}) if email and email not in {u.lower() for u in frappe.STANDARD_USERS} else None
	if not user or not works_here(user):
		return no("no such user here")
	frappe.local.login_manager.login_as(user)
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = begun["back"]


SKEW_SECONDS = 30


def described():
	"""What Caffyne needs to ask this site for a person's token (connection.run do=status)."""
	return {"client_id": client(), "authorize": "/api/method/frappe.integrations.oauth2.authorize", "token": TOKEN_PATH, "scope": SCOPE, "redirect_uri": redirect_uri()}


# ---- the table -----------------------------------------------------------------------------


def ensure_table():
	frappe.db.commit()
	_table()


def migrated():
	"""after_migrate: the table, and on a connected site Caffyne's client brought up to date."""
	from caffyne_connect import settings

	ensure_table()
	if settings.site_key():
		ensure_client()


def _table():
	frappe.db.sql(
		f"""create table if not exists `{TABLE}` (
			access char(64) not null primary key,
			refresh char(64) not null,
			family char(32) not null,
			jkt varchar(64) not null,
			sid char(64) not null,
			`user` varchar(140) not null,
			spent int not null default 0,
			revoked int not null default 0,
			created {"timestamp(6)" if frappe.db.db_type == "postgres" else "datetime(6)"} not null
		)"""
	)


def _ready():
	if TABLE not in frappe.db.get_tables(cached=False):
		ensure_table()


def _bound(where, value):
	_ready()
	got = frappe.db.sql(f"select access, refresh, family, jkt, sid, `user`, spent, revoked from `{TABLE}` where {where} = %s", (value,), as_dict=True)
	return got[0] if got else None


# ---- proofs ----


def thumbprint(jwk):
	"""A key's thumbprint."""
	need = {"crv": jwk["crv"], "kty": jwk["kty"], "x": jwk["x"], "y": jwk["y"]}
	return b64url(hashlib.sha256(json.dumps(need, separators=(",", ":"), sort_keys=True).encode()).digest())


def _hosts():
	"""The names this site answers to, for a proof's htu."""
	from urllib.parse import urlsplit

	request = getattr(frappe.local, "request", None)
	names = {str(frappe.local.site or ""), str(getattr(request, "host", "") or ""), header("X-Forwarded-Host").split(",")[0], urlsplit(frappe.utils.get_url()).netloc}
	return {n.strip().split(":")[0].lower() for n in names if n and n.strip()}


def proof(given, method, path, token=None, now=None):
	"""Checks a proof: returns (thumbprint, claims), or raises NoToken. token: the access token it must name; None at
	the token request."""
	import jwt
	from jwt.algorithms import ECAlgorithm
	from urllib.parse import urlsplit

	if not given or len(given) > 4000:
		raise NoToken("no_proof")
	try:
		head = jwt.get_unverified_header(given)
	except jwt.PyJWTError:
		raise NoToken("not_a_proof") from None
	key = head.get("jwk")
	if head.get("typ") != "dpop+jwt" or head.get("alg") != "ES256" or not isinstance(key, dict) or key.get("kty") != "EC" or key.get("crv") != "P-256" or "d" in key:
		raise NoToken("not_a_proof")
	try:
		claims = jwt.decode(given, key=ECAlgorithm.from_jwk(json.dumps(key)), algorithms=["ES256"], options={"verify_aud": False, "verify_iat": False, "verify_exp": False, "verify_nbf": False})
	except (jwt.PyJWTError, ValueError, KeyError):
		raise NoToken("proof_unverified") from None
	now = time.time() if now is None else now
	where = urlsplit(str(claims.get("htu") or ""))
	try:
		iat = float(claims.get("iat"))
	except (TypeError, ValueError):
		raise NoToken("proof_untimed") from None
	if str(claims.get("htm") or "").upper() != method.upper() or where.path != path or (where.hostname or "").lower() not in _hosts():
		raise NoToken("proof_for_another_request")
	if abs(now - iat) > PROOF_SKEW:
		raise NoToken("proof_out_of_time")
	if token is not None and claims.get("ath") != b64url(hashlib.sha256(token.encode()).digest()):
		raise NoToken("proof_for_another_token")
	jti = str(claims.get("jti") or "")
	cache = frappe.cache()
	if len(jti) < 16 or not cache.set(cache.make_key("caffyne-dpop:" + hashed(jti)), 1, nx=True, ex=PROOF_KEPT):
		raise NoToken("proof_used_before")
	return thumbprint(key), claims


# ---- a person's code (asked by their own page) ---------------------------------------------


def _paced(user):
	cache = frappe.cache()
	key = cache.make_key(f"caffyne-codes:{user}")
	count = cache.incr(key)
	if count == 1:
		cache.expire(key, 60)
	return count <= PER_MINUTE


def code(challenge):
	"""A one-time code for this session's signed-in user, for Caffyne to exchange."""
	from caffyne_connect import settings
	from caffyne_connect.api import works_here

	user = frappe.session.user
	name = client()
	challenge = str(challenge or "").strip()
	if not name or not settings.site_key():
		frappe.throw("This site is not connected to Caffyne.", frappe.PermissionError)
	if not works_here(user) or user == "Administrator":
		frappe.throw("You don't have access to Caffyne here.", frappe.PermissionError)
	if not (43 <= len(challenge) <= 128):
		frappe.throw("The code's challenge (PKCE S256) is missing.", frappe.ValidationError)
	if not _paced(user):
		frappe.throw("Too many requests. Wait a minute and try again.", frappe.RateLimitExceededError)
	doc = frappe.new_doc("OAuth Authorization Code")
	doc.client = name
	doc.user = user
	doc.scopes = SCOPE
	doc.authorization_code = secrets.token_urlsafe(32)
	doc.redirect_uri_bound_to_authorization_code = redirect_uri()
	doc.validity = "Valid"
	doc.code_challenge = challenge
	doc.code_challenge_method = "s256"
	doc.insert(ignore_permissions=True)
	return {"code": doc.authorization_code, "user": user}


def code_made(doc, method=None):
	"""Before an authorization code is saved: Caffyne's only for a desk user's own session."""
	if not doc.client or doc.client != client():
		return
	from caffyne_connect.api import works_here
	from caffyne_connect.desk import _impersonated

	user = frappe.session.user
	if str(doc.user or "") != user or user == "Administrator" or not works_here(user) or _impersonated():
		frappe.throw("You don't have access to Caffyne here.", frappe.PermissionError)
	if not doc.code_challenge or str(doc.code_challenge_method or "").lower() != "s256":
		frappe.throw("Caffyne signs in with PKCE S256 only.", frappe.PermissionError)
	doc.scopes = SCOPE
	timed.keep("caffyne-code:" + hashed(doc.authorization_code), hashed(frappe.session.sid), CODE_SECONDS)


# ---- the token request (Frappe's own endpoint) ----------------------------------------------


def _form(name):
	return str((frappe.local.form_dict or {}).get(name) or "")


def at_token_endpoint():
	"""Before Frappe's token endpoint, for Caffyne's client only: checks the proof, and revokes a family whose spent
	token is used again."""
	request = getattr(frappe.local, "request", None)
	if getattr(request, "path", "") != TOKEN_PATH:
		return
	ours = client()
	if not ours:
		return
	grant = _form("grant_type")
	if grant == "refresh_token":
		held = _bound("refresh", hashed(_form("refresh_token")))
		if not held:
			if frappe.db.get_value("OAuth Bearer Token", {"refresh_token": _form("refresh_token")}, "client") == ours:
				refuse(SignInRefused, what="not_good")
			return
	elif grant == "authorization_code":
		if frappe.db.get_value("OAuth Authorization Code", _form("code"), "client") != ours:
			return
		held = None
	else:
		return
	jkt, _claims = proof(header("DPoP"), "POST", TOKEN_PATH)
	if held:
		if held.spent or held.revoked:
			revoke_family(held.family, held.user, "refresh token reused" if held.spent else "revoked")
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
			refuse(SignInRefused, what="not_good")
		if jkt != held.jkt:
			refuse(SignInRefused, what="other_key")
		if not session_lives(held.sid, held.user):
			revoke_family(held.family, held.user, "session ended")
			frappe.db.commit()  # nosemgrep: frappe-manual-commit
			refuse(SignInRefused, what="ended")
		binding = {"jkt": jkt, "family": held.family, "sid": held.sid, "spends": held.access}
	else:
		sid = frappe.cache().get_value("caffyne-code:" + hashed(_form("code")))
		if not sid:
			refuse(SignInRefused, what="run_out")
		binding = {"jkt": jkt, "family": secrets.token_hex(16), "sid": str(sid), "spends": ""}
	frappe.local.flags.caffyne_binding = binding
	from oauthlib.oauth2 import WebApplicationServer

	from frappe.oauth import OAuthWebRequestValidator

	frappe.local.oauth_server = WebApplicationServer(OAuthWebRequestValidator(), token_expires_in=SECONDS)


def bearer_made(doc, method=None):
	"""Before a bearer token is saved: Caffyne's only from a checked request; a refresh spends the old token."""
	if not doc.client or doc.client != client():
		return
	binding = frappe.local.flags.get("caffyne_binding")
	if not binding:
		refuse(NotAllowed, right="token")
	frappe.local.flags.caffyne_binding = None
	doc.scopes = SCOPE
	doc.expires_in = SECONDS
	_ready()
	frappe.db.sql(
		f"insert into `{TABLE}` (access, refresh, family, jkt, sid, `user`, spent, revoked, created) values (%s, %s, %s, %s, %s, %s, 0, 0, %s)",
		(hashed(doc.access_token), hashed(doc.refresh_token), binding["family"], binding["jkt"], binding["sid"], str(doc.user or ""), frappe.utils.now()),
	)
	if binding["spends"]:
		frappe.db.sql(f"update `{TABLE}` set spent = 1 where access = %s", (binding["spends"],))
		for name in _active_of(doc.user, {binding["spends"]}):
			frappe.db.set_value("OAuth Bearer Token", name, "status", "Revoked", update_modified=False)


def bearer_changed(doc, method=None):
	"""When a bearer token changes: one of Caffyne's revoked here revokes its family, and Caffyne is told."""
	if doc.client != client() or doc.status != "Revoked" or not doc.has_value_changed("status"):
		return
	held = _bound("access", hashed(doc.name))
	if held and not held.revoked:
		revoke_family(held.family, held.user, "revoked on the site")


def _active_of(user, hashes):
	"""The names of a user's active Caffyne tokens whose hashes are among these."""
	names = frappe.get_all("OAuth Bearer Token", filters={"client": client(), "user": user, "status": "Active"}, pluck="name")
	return [n for n in names if hashed(n) in hashes]


def revoke_family(family, user, why):
	"""Every token of one sign-in revoked, and Caffyne told."""
	_ready()
	hashes = {r[0] for r in frappe.db.sql(f"select access from `{TABLE}` where family = %s", (family,))}
	frappe.db.sql(f"update `{TABLE}` set revoked = 1 where family = %s", (family,))
	for name in _active_of(user, hashes):
		frappe.db.set_value("OAuth Bearer Token", name, "status", "Revoked", update_modified=False)
	_tell(user, SESSION_REVOKED if why == "session ended" else CREDENTIAL_CHANGE, why)


def revoke_user(user, why):
	"""Every Caffyne token of one user revoked, and Caffyne told."""
	_ready()
	if not frappe.db.sql(f"select 1 from `{TABLE}` where `user` = %s and revoked = 0 limit 1", (user,)):
		return
	frappe.db.sql(f"update `{TABLE}` set revoked = 1 where `user` = %s", (user,))
	ours = client()
	if ours:
		frappe.db.set_value("OAuth Bearer Token", {"client": ours, "user": user, "status": "Active"}, "status", "Revoked", update_modified=False)
	_tell(user, SESSION_REVOKED, why)


# ---- a call as a person ---------------------------------------------------------------------


def session_lives(sid, user):
	"""Whether the session a family was bound to is still this user's."""
	import frappe.sessions

	sid = str(sid or "")
	if len(sid) != 64:
		return False
	if getattr(frappe.sessions, "hash_sid", None):
		got = frappe.db.sql("select user from `tabSessions` where sid = %s", (sid,))
	else:
		got = frappe.db.sql("select user from `tabSessions` where user = %s and sha2(sid, 256) = %s", (str(user or ""), sid))
	return bool(got) and str(got[0][0] or "").lower() == str(user or "").lower()


def checked(token, given_proof, method, path, now=None):
	"""A person's token and its proof checked: answers (user, actor), or raises NoToken saying why."""
	ours = client()
	if not ours or not token or len(token) > 400:
		raise NoToken("no_token")
	row = frappe.db.get_value("OAuth Bearer Token", token, ["client", "user", "status", "expiration_time", "scopes"], as_dict=True)
	if not row or row.client != ours or SCOPE not in str(row.scopes or "").split():
		raise NoToken("not_caffynes")
	held = _bound("access", hashed(token))
	if not held or held.revoked or row.status != "Active":
		raise NoToken("revoked")
	if not row.expiration_time or frappe.utils.get_datetime(row.expiration_time) <= frappe.utils.now_datetime():
		raise NoToken("run_out")
	jkt, claims = proof(given_proof, method, path, token=token, now=now)
	if jkt != held.jkt:
		raise NoToken("another_key")
	actor = (claims.get("act") or {}).get("sub") if isinstance(claims.get("act"), dict) else None
	if not isinstance(actor, str) or not actor.strip() or len(actor) > ACTOR_MOST or not actor.isprintable() or not actor.isascii():
		raise NoToken("no_actor")
	if not session_lives(held.sid, held.user):
		revoke_family(held.family, held.user, "session ended")
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		raise NoToken("session_ended")
	if not frappe.db.get_value("User", {"name": row.user, "enabled": 1, "user_type": "System User"}):
		raise NoToken("cannot_sign_in")
	return str(row.user), actor.strip()


def on_auth():
	"""A request to this app's methods with a Caffyne token is checked once and runs as the token's person."""
	from caffyne_connect import calls

	parts = header("Authorization").split(" ")
	if len(parts) != 2 or parts[0].lower() != "dpop":
		return
	request = frappe.local.request
	path = str(getattr(request, "path", "") or "")
	if not path.startswith("/api/method/caffyne_connect.") and not path.startswith("/api/v2/method/caffyne_connect."):
		return
	try:
		user, actor = checked(parts[1], header("DPoP"), request.method, path)
	except NoToken as err:
		calls.refused(f"token: {err}", "", "person")
		refuse(SignInRefused, what="token", why=str(err))
	frappe.local.flags.caffyne_person = {"user": user, "actor": actor}
	form_dict = frappe.local.form_dict
	frappe.set_user(user)
	frappe.local.form_dict = form_dict


def person(wanted=""):
	"""The person and actor a call's token lets it act as; NoToken when none, or someone else."""
	got = frappe.local.flags.get("caffyne_person")
	if not got:
		raise NoToken("no_token")
	if wanted and str(wanted).strip().lower() != got["user"].lower():
		raise NoToken("another_persons")
	return got["user"], got["actor"]


def refuse_elsewhere():
	"""Before every request: a Caffyne token presented any other way is refused."""
	parts = header("Authorization").split(" ")
	if len(parts) != 2 or parts[0].lower() != "bearer" or len(parts[1]) > 400:
		return
	ours = client()
	if ours and frappe.db.get_value("OAuth Bearer Token", parts[1], "client") == ours:
		refuse(SignInRefused, what="caffyne_only")


def whoami():
	"""For Caffyne's server: whose the call's token is."""
	from caffyne_connect.api import from_platform

	got = frappe.local.flags.get("caffyne_person")
	from_platform()
	if not got:
		raise NoToken("no_token")
	return {"user": got["user"]}


# ---- the site's own events ------------------------------------------------------------------


def user_changed(doc, method=None):
	"""on_update and on_trash of a User: someone disabled, removed or no longer a desk user loses every Caffyne token,
	and Caffyne is told."""
	gone = method == "on_trash" or not doc.enabled or doc.user_type != "System User"
	if gone:
		revoke_user(doc.name, "user removed" if method == "on_trash" else "user disabled")


def signed_out(login_manager=None):
	"""on_logout: the families bound to the session that is ending are revoked, and Caffyne told."""
	sid = getattr(frappe.session, "sid", "") or ""
	if not sid or sid == "Guest":
		return
	_ready()
	for family, user in frappe.db.sql(f"select distinct family, `user` from `{TABLE}` where sid = %s and revoked = 0", (hashed(sid),)):
		revoke_family(family, user, "session ended")


def sweep():
	"""Revokes families whose session ended without a sign-out, and removes old revoked and spent tokens."""
	if TABLE not in frappe.db.get_tables(cached=False):
		return
	for family, sid, user in frappe.db.sql(f"select distinct family, sid, `user` from `{TABLE}` where revoked = 0"):
		if not session_lives(sid, user):
			revoke_family(family, user, "session ended")
	frappe.db.sql(f"delete from `{TABLE}` where (revoked = 1 or spent = 1) and created < %s", (frappe.utils.add_days(frappe.utils.now_datetime(), -1),))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit


# ---- telling Caffyne ------------------------------------------------------------------------


def signal(user, event, why, now=None):
	"""The message for one event about one user, sealed with the push key."""
	import jwt

	from caffyne_connect import settings
	from caffyne_connect.api import fingerprint

	now = int(time.time() if now is None else now)
	said = {"event_timestamp": now, "reason_admin": {"en": why}}
	if event == CREDENTIAL_CHANGE:
		said.update({"credential_type": "x-caffyne-token", "change_type": "revoke"})
	claims = {
		"iss": frappe.utils.get_url(),
		"aud": settings.shell(),
		"iat": now,
		"jti": secrets.token_hex(16),
		"sub_id": {"format": "complex", "user": {"format": "email", "email": str(user).lower()}, "tenant": {"format": "opaque", "id": fingerprint(settings.site_key())}},
		"events": {event: said},
	}
	return jwt.encode(claims, settings.key_for("push"), algorithm="HS256", headers={"typ": "secevent+jwt"})


def _tell(user, event, why):
	"""Caffyne told, after this commit, in a short job."""
	from caffyne_connect import settings

	if not settings.site_key() or not user:
		return
	frappe.enqueue("caffyne_connect.tokens.deliver", queue="short", enqueue_after_commit=True, body=signal(user, event, why))


TRIES = 4


def deliver(body):
	"""Posts one event to Caffyne, at each address it gave this site, a few times."""
	import requests

	from caffyne_connect import settings

	addresses = [a.replace("/v1/connect/known", "/v1/connect/signal").replace("/api/connect/known", "/api/connect/signal") for a in settings._link_addresses()]
	for attempt in range(TRIES):
		for at in addresses:
			try:
				got = requests.post(at, data=body, headers={"Content-Type": "application/secevent+jwt", "Accept": "application/json"}, timeout=5)
			except requests.exceptions.RequestException:
				continue
			if got.status_code in (200, 202):
				return True
		time.sleep(2**attempt)
	frappe.logger("caffyne_connect").warning("Caffyne was not told of a revoked sign-in")
	return False
