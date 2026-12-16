"""Tells Caffyne this connector was installed or updated here, with the site's address."""

import time

import frappe

# When a message became due; cleared once Caffyne answers.
DUE = "caffyne_hello_due"
KEEP_SECONDS = 7 * 24 * 3600


def installed():
	"""A message is due after install, migrate or a connection made with a code."""
	try:
		frappe.db.set_global(DUE, str(time.time()))
		frappe.enqueue("caffyne_connect.hello.send", queue="short", enqueue_after_commit=True, deduplicate=True, job_id="caffyne-hello")
	except Exception:
		frappe.log_error(title="Caffyne could not be told of this update yet")


def addresses():
	"""Where to tell Caffyne, in order."""
	from caffyne_connect import push, settings

	given = str(push._watched().get("deliver") or "").split()
	return [f"{at}/v1/connect/heard" for at in given] or [f"{settings.caffyne()}/api/connect/heard"]


def send():
	"""Send the due message; cleared when Caffyne answered it."""
	import requests

	from caffyne_connect import settings

	if not settings.stored(DUE):
		return
	got = None
	for at in addresses():
		try:
			got = requests.post(at, json={"site": frappe.utils.get_url()}, timeout=30)
			break
		except requests.exceptions.ConnectionError:
			continue
		except requests.exceptions.RequestException:
			return
	if got is not None and got.status_code < 500 and got.status_code not in (408, 429):
		_settled()


def _settled():
	frappe.db.set_global(DUE, None)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit - a background job's own state, kept as it is reached


def retry():
	"""Sends a message still due, or drops one a week old."""
	try:
		from caffyne_connect import settings

		due = settings.stored(DUE)
		if not due:
			return
		try:
			since = float(due)
		except ValueError:
			since = 0.0
		if time.time() - since > KEEP_SECONDS:
			_settled()
			return
		send()
	except Exception:
		frappe.log_error(title="Caffyne could not be told of this update")
