"""Reading the site's own code and setup as the person: the kernel's `code` command. Read-only."""

import frappe
from caffyne_connect.refusing import Unsaid, refuse

DOES = ("search", "open", "skill", "about", "kind", "tools", "access", "methods", "screen", "function", "texts", "record_methods", "offers", "server_calls")

TAKES = ("pattern", "path", "include", "show", "context", "start", "lines", "name", "file", "doctype", "method", "of_record", "unless", "paths")


def read(do, pattern="", path="", include="", show="places", context=0, start=1, lines=None, name="", file="", doctype="", method="", of_record="", unless=None, paths=None):
	"""What the kernel's code reads (`what`), for a person the kernel has let in."""
	from caffyne_connect import act, apis, source

	if do == "search":
		return source.search(pattern, path, include, show, context)
	if do == "open":
		return source.open_(path, start, lines) if lines else source.open_(path, start)
	if do == "skill":
		return source.skill(name, file)
	if do == "about":
		return source.about_facts(doctype)
	if do == "kind":
		return act.kind(method, doctype or None, of_record or None)
	if do == "tools":
		from caffyne_connect import tools

		return tools.offered()
	if do == "access":
		from caffyne_connect import access

		return access.mine()
	if do in ("methods", "screen"):
		return (apis.methods if do == "methods" else apis.screen)(unless)
	if do == "function":
		return apis.function(method)
	if do == "record_methods":
		return apis.record_methods(doctype)
	if do in ("offers", "server_calls"):
		from caffyne_connect import routine

		if not frappe.has_permission(doctype, "read"):
			raise frappe.PermissionError
		if do == "server_calls":
			return routine._offered_functions(doctype)
		return {"offers": routine._offered(doctype), "ways": act._ways_make(act._ways_from(doctype))}
	if do == "texts":
		return source.texts(paths)
	refuse(Unsaid, needs="do", one_of=list(DOES))
