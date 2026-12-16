"""Newer releases of Caffyne Connect, made known to the site's System Managers."""

import json

import frappe

KNOWN = "caffyne_release"
TOLD = "caffyne_release_told"
SUBJECT = "Caffyne Connect"


def addresses():
	"""Where to ask Caffyne, in order."""
	from caffyne_connect import push, settings

	given = str(push._watched().get("deliver") or "").split()
	return [f"{at}/v1/connector" for at in given] or [f"{settings.caffyne()}/api/connector"]


def frappe_major():
	"""The site's Frappe major version."""
	return int(str(frappe.__version__).split(".")[0])


def soon():
	"""Asks Caffyne in the background after the current request commits."""
	try:
		frappe.enqueue("caffyne_connect.release.check", queue="short", enqueue_after_commit=True, deduplicate=True, job_id="caffyne-release")
	except Exception:
		pass


def check():
	"""Asks Caffyne for the latest release and notifies System Managers of a newer one."""
	import requests

	from caffyne_connect import __version__

	got = None
	for at in addresses():
		try:
			res = requests.get(at, params={"has": __version__, "frappe": frappe_major()}, timeout=20)
		except requests.exceptions.RequestException:
			continue
		if res.status_code == 200:
			try:
				got = res.json()
			except ValueError:
				got = None
			break
	if not isinstance(got, dict) or not got.get("latest"):
		return
	frappe.db.set_global(KNOWN, json.dumps({**_clean(got), "has": __version__}))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	_notify()


def _clean(got):
	notes = []
	for n in got.get("notes") or []:
		if isinstance(n, dict) and n.get("version"):
			notes.append({"version": str(n["version"])[:20], "lines": [str(x)[:600] for x in (n.get("lines") or [])][:20]})
	return {"latest": str(got.get("latest") or "")[:20], "least": str(got.get("least") or "")[:20], "notes": notes[:12], "more": int(got.get("more") or 0)}


def _release(text):
	from caffyne_connect.settings import _release

	return _release(text)


def known():
	"""The release this site should know of: {has, latest, least, state, notes, more, host}; state is needed, available,
	current or ""."""
	from caffyne_connect import __version__

	try:
		kept = json.loads(frappe.db.get_global(KNOWN) or "{}")
	except ValueError:
		kept = {}
	have = _release(__version__)
	latest, least = str(kept.get("latest") or ""), str(kept.get("least") or "")
	notes = [n for n in kept.get("notes") or [] if _release(n.get("version")) > have]
	state = ""
	if latest:
		state = "needed" if least and have < _release(least) else "available" if have < _release(latest) else "current"
	return {"has": __version__, "latest": latest, "least": least, "state": state, "notes": notes, "more": int(kept.get("more") or 0) if kept.get("has") == __version__ else 0, "host": host()}


def host():
	"""Where this site runs: "frappe_cloud" or "bench"."""
	return "frappe_cloud" if frappe.conf.get("fc_communication_secret") else "bench"


def _notify():
	"""Notifies each enabled System Manager once per newer version."""
	from frappe.utils.user import get_users_with_role

	now = known()
	if now["state"] not in ("available", "needed"):
		return
	key = f"{now['latest']}|{now['state']}"
	if frappe.db.get_global(TOLD) == key:
		return
	if now["state"] == "needed":
		subject = f"{SUBJECT} {now['has']} · Update needed"
		words = f"Caffyne needs {SUBJECT} {now['least']} or newer to work with this site. {now['latest']} is available."
	else:
		subject = f"{SUBJECT} {now['has']} · {now['latest']} available"
		words = f"{SUBJECT} {now['latest']} is available. This site has {now['has']}."
	for user in get_users_with_role("System Manager"):
		frappe.get_doc({"doctype": "Notification Log", "type": "Alert", "for_user": user, "subject": subject, "email_content": words, "link": "/app/caffyne"}).insert(ignore_permissions=True)
	frappe.db.set_global(TOLD, key)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit

