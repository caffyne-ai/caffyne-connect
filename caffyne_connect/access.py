"""Who on this site may use Caffyne and what each may do through it, set by a System Manager: by the site's own rules or
the company's policy engine. Until it is saved, everyone who works here has every ability."""

import json

import frappe
from caffyne_connect.refusing import refuse

ABILITIES = ("read", "write", "submit", "cancel", "delete")
POLICY = "caffyne_access"
TOKEN = ("Caffyne Connect", "Caffyne Connect", "access_engine_token")
EVERYONE_ROLE = "All"
EVERYONE = {"rules": [{"role": EVERYONE_ROLE, "abilities": list(ABILITIES)}], "engine": ""}
# Frappe's permission types, as abilities.
PTYPES = {"create": "write", "write": "write", "submit": "submit", "cancel": "cancel", "delete": "delete", "amend": "write"}
# How long the company's engine is waited for; silence is a no.
ENGINE_SECONDS = 3


class NotGiven(frappe.PermissionError):
	"""A request this site's Caffyne access does not let through."""

	refused_for = "access"


# ---- the policy ----


def policy():
	"""The policy as stored now, or EVERYONE until one is saved."""
	from caffyne_connect.settings import stored

	try:
		got = json.loads(stored(POLICY) or "null")
	except ValueError:
		got = None
	return _clean(got) if isinstance(got, dict) else json.loads(json.dumps(EVERYONE))


def _clean(given):
	"""A policy kept to its shape."""
	rules = []
	for r in given.get("rules") or []:
		if not isinstance(r, dict):
			continue
		who = {k: str(r[k]).strip() for k in ("role", "user") if str(r.get(k) or "").strip()}
		if len(who) != 1:
			continue
		rules.append({**who, "abilities": [a for a in ABILITIES if a in (r.get("abilities") or [])]})
	engine = str(given.get("engine") or "").strip()
	return {"rules": rules, "engine": engine}


def decide(request, rules):
	"""This site's own answer to an Access Evaluation request. Reads nothing from the site."""
	subject = request.get("subject") or {}
	user = str(subject.get("id") or "").casefold()
	roles = set((subject.get("properties") or {}).get("roles") or [])
	action = str((request.get("action") or {}).get("name") or "")
	if action not in ABILITIES or not user:
		return {"decision": False}
	for rule in rules:
		matches = (rule.get("user") and str(rule["user"]).casefold() == user) or (rule.get("role") and rule["role"] in roles)
		if matches and action in (rule.get("abilities") or []):
			return {"decision": True}
	return {"decision": False}


def _engine(url, request):
	"""The company's policy engine's answer; anything but a clear yes is a no."""
	import requests
	from frappe.utils.password import get_decrypted_password

	headers = {"Content-Type": "application/json", "Accept": "application/json"}
	token = get_decrypted_password(*TOKEN[:2], fieldname=TOKEN[2], raise_exception=False)
	if token:
		headers["Authorization"] = f"Bearer {token}"
	try:
		got = requests.post(url, json=request, headers=headers, timeout=ENGINE_SECONDS)
		said = got.json() if got.status_code == 200 else None
	except Exception:  # noqa: BLE001 - silent or broken: a no, said as such
		said = None
	if not isinstance(said, dict) or not isinstance(said.get("decision"), bool):
		return {"decision": False, "context": {"engine": "silent"}}
	return said


def actor():
	"""Who acts for the person (web, phone, mcp:<client>, a2a:<agent>, routine:<id>), or "page"."""
	return str(frappe.local.flags.get("caffyne_actor") or "page")[:200]


def request_for(action, resource=None, user=None):
	"""The Access Evaluation request for this person and action on a resource."""
	user = user or frappe.session.user
	resource = resource or {}
	return {
		"subject": {"type": "user", "id": user, "properties": {"roles": sorted(frappe.get_roles(user))}},
		"action": {"name": action},
		"resource": {"type": str(resource.get("type") or "site"), "id": str(resource.get("id") or resource.get("type") or frappe.local.site)},
		"context": {"agent": "caffyne", "actor": actor()},
	}


def evaluate(request):
	"""The answer to an Access Evaluation request, kept for the rest of the request."""
	kept = frappe.local.flags.get("caffyne_access_kept")
	if kept is None:
		kept = frappe.local.flags.caffyne_access_kept = {}
	key = json.dumps(request, sort_keys=True, default=str)
	if key not in kept:
		said = kept.get("") or kept.setdefault("", policy())
		kept[key] = _engine(said["engine"], request) if said["engine"] else decide(request, said["rules"])
	return kept[key]


def allowed(action, resource=None, user=None):
	"""Whether the person may do this through Caffyne here."""
	return evaluate(request_for(action, resource, user)).get("decision") is True


def _why(answer, action):
	"""A no as facts: the action refused, the company's engine's own reason where it gave one (`theirs`), and whether it
	did not answer (`silent`)."""
	context = (answer.get("context") or {}) if isinstance(answer, dict) else {}
	got = context.get("reason_user") if isinstance(context.get("reason_user"), dict) else {}
	theirs = next((str(v) for v in got.values() if str(v).strip()), "")
	return {"action": action, **({"theirs": theirs} if theirs else {}), **({"silent": True} if context.get("engine") == "silent" else {})}


# ---- where it holds ----


def working():
	"""Whether this request is Caffyne's work here, never one the person makes on the site themselves."""
	from caffyne_connect.grants import header
	from caffyne_connect.kept import acting_said

	return bool(frappe.local.flags.get("caffyne_pass") or acting_said() or header("X-Caffyne-Site-Key"))


def refuse_unless(action="read", resource=None):
	"""Refuses the request unless the person it acts as may do this through Caffyne."""
	user = frappe.session.user
	if not user or user == "Guest":
		return
	answer = evaluate(request_for(action, resource, user))
	if answer.get("decision") is not True:
		refuse(NotGiven, **_why(answer, action))


def checked():
	"""The request hook: refuses Caffyne's work as a person who may not use Caffyne, and holds permission checks to
	their abilities."""
	if not working():
		return
	frappe.local.flags.caffyne_access = True
	refuse_unless("read")


def install():
	"""Frappe's permission check answers no for a change the person may not make through Caffyne."""
	import sys

	import frappe.permissions as permissions

	original = permissions.has_permission
	if getattr(original, "_caffyne_access", False):
		return

	def has_permission(doctype, ptype="read", doc=None, user=None, *args, **kwargs):
		action = PTYPES.get(str(ptype or ""))
		if action and doctype and frappe.local.flags.get("caffyne_access") and (user is None or str(user).casefold() == str(frappe.session.user).casefold()):
			name = getattr(doc, "name", None) if doc is not None and not isinstance(doc, str) else doc
			answer = evaluate(request_for(action, {"type": doctype, "id": name or doctype}))
			if answer.get("decision") is not True:
				frappe.local.flags.caffyne_access_refused = _why(answer, action)
				return False
		return original(doctype, ptype, doc, user, *args, **kwargs)

	has_permission._caffyne_access = True
	has_permission._caffyne_scoped = getattr(original, "_caffyne_scoped", False)
	has_permission.__wrapped__ = original
	for module in list(sys.modules.values()):
		if getattr(module, "has_permission", None) is original:
			try:
				module.has_permission = has_permission
			except (AttributeError, TypeError):
				continue


# ---- asked from outside: the same shape ----


@frappe.whitelist(methods=["POST"])
def evaluation(subject=None, action=None, resource=None, context=None):
	"""Answers an access question by this site's policy: for a person about themselves, or for a System Manager about
	anyone here."""
	subject = frappe.parse_json(subject) if isinstance(subject, str) else (subject or {})
	action = frappe.parse_json(action) if isinstance(action, str) else (action or {})
	resource = frappe.parse_json(resource) if isinstance(resource, str) else (resource or {})
	user = str(subject.get("id") or frappe.session.user)
	if user.casefold() != str(frappe.session.user).casefold():
		frappe.only_for("System Manager")
	if not str(action.get("name") or ""):
		frappe.throw("An evaluation names its action.", frappe.ValidationError)
	return evaluate(request_for(str(action["name"]), resource, user))


def mine():
	"""The signed-in person's abilities through Caffyne here ({ability: true|false})."""
	return {a: allowed(a) for a in ABILITIES}


# ---- the Caffyne page ----


@frappe.whitelist()
def setting():
	"""What the Caffyne page shows of Caffyne access: the rules, whether a policy engine decides, the roles a rule may
	name, and whether the person may change it (a System Manager)."""
	from frappe.utils.password import get_decrypted_password

	said = policy()
	may = "System Manager" in frappe.get_roles()
	roles = frappe.get_all("Role", filters={"disabled": 0, "desk_access": 1}, pluck="name", order_by="name asc") if may else []
	return {
		"rules": said["rules"],
		"engine": said["engine"] if may else bool(said["engine"]),
		"engine_token": bool(get_decrypted_password(*TOKEN[:2], fieldname=TOKEN[2], raise_exception=False)) if may else False,
		"abilities": list(ABILITIES),
		"roles": [EVERYONE_ROLE, *[r for r in roles if r != EVERYONE_ROLE]],
		"mine": mine(),
		"may_change": may,
	}


@frappe.whitelist(methods=["POST"])
def save(rules=None, engine="", engine_token=None):
	"""Keeps Caffyne access as a System Manager sets it. engine: the company's policy engine address, or "" for this
	site's rules; engine_token: its token (None leaves it, "" removes it)."""
	frappe.only_for("System Manager")
	from frappe.utils.password import remove_encrypted_password, set_encrypted_password

	rules = frappe.parse_json(rules) if isinstance(rules, str) else (rules or [])
	cleaned = _clean({"rules": rules, "engine": engine})
	if cleaned["engine"] and not (cleaned["engine"].startswith("https://") or frappe.conf.get("allow_tests") or frappe.conf.get("developer_mode")):
		frappe.throw("A policy engine's address starts with https://.", frappe.ValidationError)
	frappe.db.after_rollback.add(frappe.clear_cache)
	frappe.db.set_global(POLICY, json.dumps(cleaned))
	if engine_token is not None:
		if str(engine_token):
			set_encrypted_password(*TOKEN[:2], str(engine_token), fieldname=TOKEN[2])
		else:
			remove_encrypted_password(*TOKEN[:2], fieldname=TOKEN[2])
	return setting()
