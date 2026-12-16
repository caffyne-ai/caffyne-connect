"""Whether a server script uses only what the site's script sandbox offers. Read-only."""

import ast


def problems_in(script, script_type="API"):
	"""What of a script the sandbox lacks, each as facts ({line, kind: compile, import, undefined or not_offered, name?,
	message?}); empty when there is nothing."""
	from frappe.utils.safe_exec import get_safe_globals

	problems = []
	try:
		from RestrictedPython import compile_restricted

		compile_restricted(script or "", "<server script>", "exec")
	except SyntaxError as err:
		return [{"line": err.lineno, "kind": "compile", "message": str(err.msg or err)}]
	tree = ast.parse(script or "")
	given = get_safe_globals()
	known = set(given) | set(dir(__builtins__) if not isinstance(__builtins__, dict) else __builtins__)
	known |= {"doc", "method", "args"} if script_type != "API" else set()
	defined = set()
	for node in ast.walk(tree):
		if isinstance(node, (ast.Import, ast.ImportFrom)):
			problems.append({"line": node.lineno, "kind": "import"})
		elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
			defined.add(node.id)
		elif isinstance(node, (ast.FunctionDef, ast.Lambda)):
			if isinstance(node, ast.FunctionDef):
				defined.add(node.name)
			defined.update(a.arg for a in node.args.args)
		elif isinstance(node, ast.arg):
			defined.add(node.arg)
		elif isinstance(node, ast.ExceptHandler) and node.name:
			defined.add(node.name)
	for node in ast.walk(tree):
		if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in known and node.id not in defined:
			problems.append({"line": node.lineno, "kind": "undefined", "name": node.id})
		if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "frappe" and node.value.id not in defined:
			if node.attr not in given["frappe"]:
				problems.append({"line": node.lineno, "kind": "not_offered", "name": f"frappe.{node.attr}"})
		if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name) \
				and node.value.value.id == "frappe" and node.value.attr in ("utils", "db", "qb"):
			inner = given["frappe"][node.value.attr]
			if isinstance(inner, dict) and node.attr not in inner:
				problems.append({"line": node.lineno, "kind": "not_offered", "name": f"frappe.{node.value.attr}.{node.attr}"})
	seen = []
	for p in problems:
		if p not in seen:
			seen.append(p)
	return seen[:30]
