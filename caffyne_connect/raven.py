"""Caffyne in Raven: a bot people talk to, answering as the person who asked."""

import hashlib
import hmac
import json
import re
import time

import frappe
from caffyne_connect.refusing import NotAllowed, Unknown, refuse

from caffyne_connect.api import reached_by_call

BOT = "caffyne_raven_bot"
BOT_NAME = "Caffyne"
DELIVER_WAIT = 20


def installed():
	"""Whether Raven is on this site (its bot record is)."""
	return bool(frappe.db.exists("DocType", "Raven Bot"))


def bot():
	"""The Caffyne bot's Raven Bot record, or None."""
	from caffyne_connect.settings import stored

	name = stored(BOT) or ""
	return frappe.get_doc("Raven Bot", name) if name and installed() and frappe.db.exists("Raven Bot", name) else None


@frappe.whitelist()
def state():
	"""What the Caffyne page shows: whether Raven is here, whether Caffyne has joined it, and who may change that."""
	return {"installed": installed(), "joined": bool(bot()), "may_change": "System Manager" in frappe.get_roles()}


@frappe.whitelist(methods=["POST"])
def setup():
	"""Caffyne joins Raven as a bot, for a System Manager."""
	frappe.only_for("System Manager")
	if not installed():
		frappe.throw("Raven is not installed on this site.", frappe.ValidationError)
	if not bot():
		made = frappe.get_doc({"doctype": "Raven Bot", "bot_name": BOT_NAME, "description": "Ask Caffyne about your work here. It answers as you, with your permissions."})
		made.insert()
		frappe.db.set_global(BOT, made.name)
	return state()


def _plain(html):
	return re.sub(r"\s+", " ", frappe.utils.strip_html(str(html or ""))).strip()


def _addressed(doc, raven_user):
	"""Whether a message is to the bot: in a direct message with it, or mentioning it."""
	channel = frappe.db.get_value("Raven Channel", doc.channel_id, ["is_direct_message", "dm_user_1", "dm_user_2"], as_dict=True) if doc.get("channel_id") else None
	if channel and channel.is_direct_message and raven_user in (channel.dm_user_1, channel.dm_user_2):
		return True
	return any(str(m.get("user") or "") == raven_user for m in doc.get("mentions") or [])


def heard(doc, method=None):
	"""Tells Caffyne of a person's message to the bot after the commit. Never fails the message."""
	try:
		if doc.get("is_bot_message") or (doc.get("message_type") or "Text") != "Text":
			return
		found = bot()
		if not found or not found.raven_user or not _addressed(doc, found.raven_user):
			return
		words = _plain(doc.get("text"))
		if not words:
			return
		frappe.enqueue("caffyne_connect.raven.deliver", queue="short", enqueue_after_commit=True,
			told={"channel": doc.channel_id, "message": doc.name, "user": doc.owner, "text": words[:20000]})
	except Exception:  # noqa: BLE001 - a message is never stopped by this
		frappe.log_error(title="Caffyne: a Raven message could not be told")


def _addresses():
	from caffyne_connect import push, settings

	given = str(push._watched().get("deliver") or "").split()
	return [f"{at}/v1/connect/raven" for at in given] or [f"{settings.caffyne()}/api/connect/raven"]


def deliver(told):
	"""Tells Caffyne of a message to the bot."""
	import requests

	from caffyne_connect import settings
	from caffyne_connect.api import fingerprint

	key = settings.site_key()
	if not key:
		return
	body = json.dumps({"site": frappe.utils.get_url(), "fingerprint": fingerprint(key), "at": time.time(), **told}, separators=(",", ":")).encode()
	seal = "v1=" + hmac.new(settings.key_for("push").encode(), b"v1.raven." + body, hashlib.sha256).hexdigest()
	for at in _addresses():
		try:
			got = requests.post(at, data=body, headers={"Content-Type": "application/json", "X-Caffyne-Seal": seal, "Idempotency-Key": str(told.get("message") or "")}, timeout=DELIVER_WAIT)
		except requests.exceptions.RequestException:
			continue
		if got.status_code in (200, 202):
			return


@reached_by_call
def reply(user, channel, text):
	"""Posts Caffyne's answer in the channel as the bot, for the person who asked, only into a channel they are a member
	of."""
	found = bot()
	if not found:
		refuse(Unknown, what="raven_bot")
	asker = frappe.session.user
	theirs = frappe.db.get_value("Raven User", {"user": asker}, "name")
	member = theirs and (
		frappe.db.exists("Raven Channel Member", {"channel_id": channel, "user_id": theirs})
		or frappe.db.exists("Raven Channel", {"name": channel, "is_direct_message": 1, "dm_user_1": ["in", [theirs, found.raven_user]], "dm_user_2": ["in", [theirs, found.raven_user]]})
	)
	if not member:
		refuse(NotAllowed, right="channel", name=channel)
	return {"message": found.send_message(channel, str(text or "")[:20000], markdown=True)}
