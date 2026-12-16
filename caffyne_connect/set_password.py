"""The password page in Caffyne's look, on a site Caffyne made; other sites keep their own."""

import frappe
from frappe.website.page_renderers.base_renderer import BaseRenderer
from frappe.website.utils import build_response

from caffyne_connect import settings

ROUTE = "update-password"
TEMPLATE = "caffyne_connect/templates/caffyne_set_password.html"


class SetPassword(BaseRenderer):
	"""A page renderer, asked before the site's own for every website path."""

	def can_render(self):
		return self.path.strip("/ ") == ROUTE and settings.made()

	def render(self):
		html = frappe.render_template(TEMPLATE, context())
		return build_response(self.path, html, 200, {"Cache-Control": "no-store"})


def context():
	signed_in = frappe.session.user != "Guest"
	return {
		"lang": frappe.local.lang or "en",
		# The business's name: its company, not the website's default name.
		"site_name": frappe.defaults.get_global_default("company") or "",
		"key": str(frappe.form_dict.get("key") or ""),
		"signed_in": signed_in,
		"csrf": frappe.sessions.get_csrf_token() if signed_in else "",
	}
