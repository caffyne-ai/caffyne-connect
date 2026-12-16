"""Sends an email drafted in Caffyne the way the site sends one, as the person, recorded as a Communication on its
record."""

import base64
import os
import re
from html import escape
from urllib.parse import urlencode

import frappe

from caffyne_connect import ends
from caffyne_connect.act import _background_jobs
from caffyne_connect.refusing import Misshapen, NoMailAccount, NotAllowed, Unknown, Unsaid, Unsettled, refuse

_IMG = re.compile(r"""<img\b[^>]*?\bsrc=(["'])(?P<src>[^"']+)\1""", re.I)


def _unembedded(html):
	"""The draft with every embed marker removed; only markers added here remain."""
	from frappe.email.email_body import EMBED_PATTERN

	html = html or ""
	while EMBED_PATTERN.search(html):
		html = EMBED_PATTERN.sub("", html)
	return html


def _embedded(html):
	"""Marks each image that is one of this site's public files for embedding."""
	site = frappe.utils.get_url().rstrip("/")

	def mark(m):
		src = m.group("src")
		path = src[len(site) :] if src.startswith(site) else src
		if not path.startswith("/files/") or not frappe.db.exists("File", {"file_url": path, "is_private": 0}):
			return m.group(0)
		return m.group(0).replace(f"src={m.group(1)}{src}{m.group(1)}", f"embed={m.group(1)}{path}{m.group(1)}")

	return _IMG.sub(mark, html or "")


_WRITTEN_IN = re.compile(r"""(<img\b[^>]*?)\bsrc=(["'])data:image/(png|jpeg|gif);base64,([A-Za-z0-9+/=]+)\2""", re.I)


def _carried(html):
	"""Embeds each data: URI image as a temporary private file; returns the paths to remove afterwards."""
	made = []

	def put(m):
		name = f"caffyne-{frappe.generate_hash(length=16)}.{m.group(3).lower()}"
		path = frappe.get_site_path("private", "files", name)
		with open(path, "wb") as f:
			f.write(base64.b64decode(m.group(4)))
		made.append(path)
		return f"{m.group(1)}embed={m.group(2)}/private/files/{name}{m.group(2)}"

	return _WRITTEN_IN.sub(put, html or ""), made


_KNOWN = {"to", "cc", "bcc", "subject", "html", "about", "also_about", "attachments", "files", "pdf", "print_format", "when", "send_after"}

# Placeholder for the record's PDF link, replaced when sent.
PDF_PLACE = "{{pdf}}"


def _queue(communication):
	return frappe.get_all("Email Queue", filters={"communication": communication}, fields=["name", "status", "error"], order_by="creation asc")


def _files(urls):
	"""Resolves each file to attach to a File the person may read; one they may not stops the send."""
	names = []
	for url in urls:
		if not (isinstance(url, str) and url):
			continue
		found = frappe.get_all("File", filters={"file_url": url}, pluck="name", order_by="creation asc")
		mine = next((n for n in found if frappe.has_permission("File", "read", doc=frappe.get_doc("File", n))), None)
		if mine is None:
			said = url.rsplit("/", 1)[-1]
			if found:
				refuse(NotAllowed, right="read", doctype="File", name=said, attaching=True)
			refuse(Unknown, what="file", name=said)
		names.append(mine)
	return names


def _printed(d):
	"""The record whose PDF is included and its print format; refused where the site would not print it for this person."""
	if not d.get("pdf"):
		return None
	if d["pdf"] not in ("attached", "link"):
		refuse(Misshapen, what="pdf", one_of=["attached", "link"])
	about = d.get("about") or {}
	if not (about.get("doctype") and about.get("name")):
		refuse(Unsaid, needs="about", do="mail")
	from caffyne_connect.routine import _unprintable

	doc = frappe.get_doc(about["doctype"], about["name"])
	why = _unprintable(doc)
	if why:
		refuse(NotAllowed, right="print", doctype=doc.doctype, name=doc.name, why=why)
	fmt = d.get("print_format") or doc.meta.default_print_format or "Standard"
	if fmt != "Standard" and not frappe.db.exists("Print Format", {"name": fmt, "doc_type": doc.doctype, "disabled": 0}):
		has = frappe.get_all("Print Format", filters={"doc_type": doc.doctype, "disabled": 0}, pluck="name", order_by="name asc")
		refuse(Unknown, what="print_format", doctype=doc.doctype, name=fmt, among=has)
	return doc, fmt


def _shared(html, doc, fmt):
	"""The body with PDF_PLACE replaced by a link to the record's PDF; returns the body and its expiry."""
	if PDF_PLACE not in html:
		refuse(Unsaid, needs="pdf_place", place=PDF_PLACE)
	if not hasattr(doc, "get_document_share_key"):
		refuse(Unknown, what="share_link")
	key = doc.get_document_share_key()
	until = frappe.db.get_value("Document Share Key", {"key": key}, "expires_on")
	url = f"{frappe.utils.get_url()}/api/method/frappe.utils.print_format.download_pdf?" + urlencode({"doctype": doc.doctype, "name": doc.name, "format": fmt, "key": key})
	return html.replace(PDF_PLACE, escape(url)), until


# ---- the sender ----

_SHOWN_EVERYWHERE = ("PNG", "JPEG", "GIF")


def picture(url):
	"""A public image on this site an email can use: its URL and size, or None (the kernel's `picture`)."""
	url = str(url or "").strip()
	site = frappe.utils.get_url().rstrip("/")
	url = url[len(site) :] if url.startswith(site + "/") else url
	if not url.startswith("/files/") or not frappe.db.exists("File", {"file_url": url, "is_private": 0}):
		return None
	try:
		from PIL import Image

		with Image.open(frappe.get_site_path("public", url.lstrip("/"))) as im:
			if im.format not in _SHOWN_EVERYWHERE or not (im.width and im.height):
				return None
			return {"src": url, "width": im.width, "height": im.height}
	except Exception:
		return None


def address_shown(name):
	"""An address as its country's Address Template writes it (markup), where the person may read it (the kernel's
	`address`)."""
	from frappe.contacts.doctype.address.address import get_address_display

	if not frappe.has_permission("Address", "read", name):
		return ""
	try:
		return str(get_address_display(frappe.get_doc("Address", name).as_dict()) or "")
	except Exception:  # noqa: BLE001 - an address or template that cannot be rendered is left out of the foot
		return ""


def sent(draft, key):
	"""Sends a draft the person approved, as them, at most once per key (the kernel's `mail`). Returns the
	Communication, its records and its Email Queue entries."""
	from caffyne_connect.kept import once

	d = frappe.parse_json(draft) if isinstance(draft, str) else (draft or {})
	out = once(key, lambda: _sent(d))
	frappe.db.commit()
	# Read after the commit.
	if out.get("communication"):
		out["queue"] = _queue(out["communication"])
	return out


def _given(files):
	"""Files Caffyne gives whole ({name, content base64}), attached as private Files on the Communication."""
	import binascii

	out = []
	for f in files or []:
		name = os.path.basename(str((f or {}).get("name") or "")).strip()
		if not name:
			refuse(Unsaid, needs="file_name", do="mail")
		try:
			content = base64.b64decode(str(f.get("content") or ""), validate=True)
		except (binascii.Error, ValueError):
			refuse(Misshapen, what="file_content", name=name)
		out.append({"fname": name, "fcontent": content})
	return out


def _sent(d):
	from frappe.core.doctype.communication.email import make
	from frappe.core.doctype.file.utils import get_content_hash

	if not (d.get("to") or d.get("cc") or d.get("bcc")):
		refuse(Unsaid, needs="to", do="mail")
	# An unsupported draft key is refused, never ignored.
	unknown = sorted(k for k in d if k not in _KNOWN and d.get(k) not in (None, "", []))
	if unknown:
		refuse(Unknown, what="mail_options", names=list(unknown))
	about = d.get("about") or {}
	jobs = _background_jobs()
	later = frappe.utils.get_datetime(d["send_after"]) if d.get("send_after") else None
	if later and later <= frappe.utils.now_datetime():
		refuse(Misshapen, what="send_after", at=f"{later:%Y-%m-%d %H:%M}", now=f"{frappe.utils.now_datetime():%Y-%m-%d %H:%M}")
	now = not later and (d.get("when") == "now" or (d.get("when") != "queue" and jobs == "off"))
	attachments = _files(d.get("attachments") or [])
	given = _given(d.get("files"))
	printed = _printed(d)
	html, until = d.get("html") or "", None
	if printed and d["pdf"] == "link":
		html, until = _shared(html, *printed)
	# The stored Communication is cleaned; the email is sent from the HTML as written.
	content, pictures = _carried(_embedded(_unembedded(html)))
	try:
		out = make(
			recipients=d.get("to") or "",
			cc=d.get("cc") or None,
			bcc=d.get("bcc") or None,
			subject=d.get("subject") or "",
			content=html,
			doctype=about.get("doctype") or None,
			name=about.get("name") or None,
			attachments=[*attachments, *given] or None,
			send_email=0,
			send_after=later,
		)
		kept = frappe.get_doc("Communication", out.get("name"))
		_linked(kept, d.get("also_about"))
		# The email carries exactly the files the card showed, or nothing is sent.
		asked = [frappe.db.get_value("File", n, "file_url") for n in attachments]
		if printed and d["pdf"] == "attached":
			asked.append(_pdf_on(kept, *printed))
		on_it = frappe.get_all("File", filters={"attached_to_doctype": "Communication", "attached_to_name": kept.name}, fields=["file_url", "content_hash"])
		# Known by content: the site renames a file whose name another file already holds.
		held = {r.content_hash: r.file_url for r in on_it if r.content_hash}
		asked += [held.get(get_content_hash(g["fcontent"])) or f"given:{g['fname']}" for g in given]
		missing = [u for u in asked if u not in {r.file_url for r in on_it}]
		if missing:
			refuse(Unsettled, what="files_missing", missing=len(missing), of=len(asked))
		if not _outgoing(kept):
			refuse(NoMailAccount)
		kept.content = content
		_handed(kept, asked)
		_all_reached(kept, d)
		if now:
			_goes_now(kept)
	finally:
		for path in pictures:
			if os.path.exists(path):
				os.remove(path)
	communication = out.get("name")
	goes = {"files": [*(frappe.db.get_value("File", n, "file_name") for n in attachments), *(g["fname"] for g in given)]}
	if printed:
		goes.update(pdf=printed[0].name, format=printed[1], **({"until": str(until)} if until else {}))
	seen = _print_seen(*printed) if printed else None
	return {
		**({"printed": seen} if seen else {}),
		"communication": communication,
		"kept_on": _kept_on(kept),
		"goes": goes,
		"queue": _queue(communication),
		"sends": "later" if later else "now" if now else "queue",
		**({"later": str(later)} if later else {}),
		"background_jobs": jobs,
		**({"not_sent_to": out["emails_not_sent_to"]} if out.get("emails_not_sent_to") else {}),
	}


def _linked(kept, records):
	"""Keeps the email on each other record it is about, by its Timeline Links; each must be one the person may open."""
	wanted = []
	for r in records or []:
		doctype, name = (r or {}).get("doctype"), (r or {}).get("name")
		if not (doctype and name) or (doctype, name) == (kept.reference_doctype, kept.reference_name) or (doctype, name) in wanted:
			continue
		if not (frappe.db.exists("DocType", doctype) and frappe.db.exists(doctype, name)):
			refuse(Unknown, what="record", doctype=doctype, name=name)
		if not frappe.has_permission(doctype, "read", doc=name):
			refuse(NotAllowed, right="read", doctype=doctype, name=name)
		wanted.append((doctype, name))
	if not wanted:
		return
	for doctype, name in wanted:
		kept.add_link(doctype, name)
	kept.flags.skip_add_signature = True
	kept.save(ignore_permissions=True)


def _kept_on(kept):
	"""The records the email is kept on, as the site recorded them."""
	on = [(kept.reference_doctype, kept.reference_name)] if kept.reference_doctype and kept.reference_name else []
	on += [(l.link_doctype, l.link_name) for l in kept.get("timeline_links") or [] if (l.link_doctype, l.link_name) not in on]
	return [{"doctype": doctype, "name": name} for doctype, name in on]


def _address(said):
	"""An address as a bare lower-case address."""
	return (frappe.utils.parse_addr(str(said or "").strip())[1] or "").strip().lower()


def _all_reached(kept, d):
	"""Every requested recipient must be queued, or nothing is sent and the person is told who was left out."""
	asked = {a for a in (_address(x) for k in ("to", "cc", "bcc") for x in frappe.utils.split_emails(d.get(k) or "")) if a}
	if not asked:
		return
	entries = frappe.get_all("Email Queue", filters={"communication": kept.name}, pluck="name")
	queued = {_address(r) for r in frappe.get_all("Email Queue Recipient", filters={"parent": ["in", entries]}, pluck="recipient")} if entries else set()
	left = sorted(asked - queued)
	if not left:
		return
	about = {"doctype": kept.reference_doctype, "name": kept.reference_name} if kept.reference_doctype and kept.reference_name else None
	why = []
	for a in left:
		off = frappe.get_all("Email Unsubscribe", filters={"email": a}, fields=["reference_doctype", "reference_name", "global_unsubscribe"])
		if any(u.global_unsubscribe for u in off):
			why.append({"address": a, "unsubscribed": "all"})
		elif about and any(u.reference_doctype == kept.reference_doctype and u.reference_name == kept.reference_name for u in off):
			why.append({"address": a, "unsubscribed": "about", **about})
		else:
			why.append({"address": a})
	refuse(Unsettled, what="not_reached", left=why)


def _outgoing(kept):
	return kept.get_outgoing_email_account()


def _print_seen(doc, fmt):
	from caffyne_connect.routine import print_seen

	try:
		return print_seen(frappe.get_doc(doc.doctype, doc.name), fmt)
	except Exception:
		frappe.local.message_log = []
		return None


def _pdf_on(kept, doc, fmt):
	"""The record's PDF, printed now as the person and stored as a private File on the Communication, before the send."""
	from caffyne_connect.routine import printed

	data = printed(doc, fmt)
	f = frappe.get_doc({"doctype": "File", "file_name": f"{doc.name.replace('/', '-')}.pdf", "content": data, "is_private": 1,
		"attached_to_doctype": "Communication", "attached_to_name": kept.name})  # fmt: skip
	f.insert(ignore_permissions=True)
	return f.file_url


def _handed(kept, asked):
	"""Hands the Communication to the site's own send with exactly the requested files. Only queued here."""
	own = type(kept).get_attachments
	kept.get_attachments = lambda: _only_asked(own(kept), asked)
	kept.send_email(now=0)


def _goes_now(kept):
	"""Sends the queued email once its transaction commits."""
	from caffyne_connect.transaction import at_its_end

	entries = frappe.get_all("Email Queue", filters={"communication": kept.name}, pluck="name", order_by="creation asc")
	if not entries:
		return
	def go():
		for entry in entries:
			frappe.get_doc("Email Queue", entry).send()

	at_its_end(go, lambda: None)


def _only_asked(files, asked):
	seen, out = set(), []
	for f in files or []:
		if f.get("file_url") in asked and f.get("file_url") not in seen:
			seen.add(f.get("file_url"))
			out.append(f)
	return out


_SAID = re.compile(r"\{\{(.*?)\}\}", re.S)
_TAG = re.compile(r"\{%.*?%\}|\{#.*?#\}", re.S)
_FIELD = re.compile(r"""\bdoc(?:\.(\w+)|\[\s*["'](\w+)["']\s*\]|\.get\(\s*["'](\w+)["'])""")


def preview(notification, doctype, name=None, values=None):
	"""What one of the site's mail rules (a Notification sent by email) would send for a record, rendered the way its
	send renders it, as the person: its subject, its message and whom it goes to. The record as it stands, or an
	unsaved one built of `values` as a make builds it; then what its own form works out before a save (its controller's
	set_missing_values and calculate_taxes_and_totals, where it has them). A part of the words the site
	can only fill in when it sends (a field not yet set, a template that cannot be rendered here) is its field's label in
	‹ › and is named in `filled_when_sent`. Nothing is saved or sent (the kernel's `mail_preview`)."""
	from frappe.email.doctype.notification.notification import get_comments_for_context, get_context

	rule = frappe.get_doc("Notification", notification)
	if rule.document_type != doctype:
		refuse(Misshapen, what="notification")
	given = frappe.parse_json(values) if isinstance(values, str) else (values or {})
	if not isinstance(given, dict):
		refuse(Misshapen, what="values")
	if name:
		doc = frappe.get_doc(doctype, name)
		if not doc.has_permission("read"):
			refuse(NotAllowed, right="read", doctype=doctype)
	elif not frappe.has_permission(doctype, "create"):
		refuse(NotAllowed, right="create", doctype=doctype)
	meta = frappe.get_meta(doctype)
	frappe.db.savepoint("mail_preview")
	try:
		if name:
			doc.update({k: v for k, v in given.items() if meta.has_field(k)})
		else:
			from caffyne_connect.routine import _build

			# Built as the make that follows builds it, its defaults and missing values as its form fills them.
			doc = _build({"type": doctype, "values": given})
		if given:
			_worked_out(doc, fill=bool(name))
		unset = set() if name else {f for f in _fields_in(rule.subject, rule.message) if f not in given and not doc.get(f)}
		context = get_context(doc)
		context.update({"alert": rule, "comments": get_comments_for_context(doc) if name else []})
		if rule.is_standard:
			rule.load_standard_properties(context)
		labels = []
		subject = _rendered(rule.subject or "", context, unset, meta, labels)
		message = _rendered(rule.message or "", context, unset, meta, labels)
		try:
			to, cc, bcc = rule.get_list_of_recipients(doc, context)
		except Exception:  # noqa: BLE001 - whom it goes to is then said by the rule's own lines
			frappe.local.message_log = []
			to, cc, bcc = [], [], []
	finally:
		ends.undo("mail_preview")
	return {"subject": subject, "message": message, "to": sorted(to), "cc": sorted(cc), "bcc": sorted(bcc), "filled_when_sent": list(dict.fromkeys(labels))}


# What a record's own form works out before it saves, run here in memory where its controller has it.
_WORKED_OUT = ("set_missing_values", "calculate_taxes_and_totals")


def _worked_out(doc, fill=True):
	"""The record's own figures and defaults as its form works them out before a save (fill: its missing values too,
	the rates given kept); a step that cannot run here is left, and whatever it needed stays a part the site fills in."""
	from caffyne_connect.routine import _missing_filled

	for step in _WORKED_OUT if fill else _WORKED_OUT[1:]:
		if not callable(getattr(doc, step, None)):
			continue
		try:
			_missing_filled(doc) if step == "set_missing_values" else getattr(doc, step)()
		except Exception:  # noqa: BLE001 - not worked out here: its fields stay unset
			frappe.local.message_log = []


def _fields_in(*templates):
	"""The record's fields a template reads (doc.x, doc["x"], doc.get("x"))."""
	return {next(g for g in m.groups() if g) for t in templates for m in _FIELD.finditer(t or "")}


def _label(meta, field):
	return meta.get_label(field) if field != "name" else frappe._("ID")


def _stand_in(expr, meta, labels):
	"""A part the site fills in when it sends, said by its field's label."""
	fields = _fields_in(expr)
	label = _label(meta, sorted(fields)[0]) if fields else frappe._("a value")
	labels.append(label)
	return f"‹{label}›"


def _rendered(template, context, unset, meta, labels):
	"""The template rendered as the rule's send renders it; a part reading a field not yet set, or every part where the
	template cannot be rendered, said by its label."""
	if "{" not in template:
		return template
	held = _SAID.sub(lambda m: _stand_in(m.group(1), meta, labels) if _fields_in(m.group(1)) & unset else m.group(0), template)
	try:
		return frappe.render_template(held, context, restrict_globals=True)
	except Exception:  # noqa: BLE001 - not renderable here: each part by its label, never the template's own marks
		frappe.local.message_log = []
		return _TAG.sub("", _SAID.sub(lambda m: _stand_in(m.group(1), meta, labels), template))
