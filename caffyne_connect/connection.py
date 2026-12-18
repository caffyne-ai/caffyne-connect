"""The site's link to Caffyne (`connection`): asked by Caffyne's server with the site key, or by the person's own page."""

from caffyne_connect import api, chain, connect, desk, moving, settings, tokens
from caffyne_connect.refusing import RoutineBound, Unsaid, refuse

# Who may ask for each `do`: the server (site key) or the person's page (their session).
DOES = {
	"status": ("server", lambda a: api.status()),
	"pulse": ("server", lambda a: api.pulse(a.get("user") or "")),
	"person": ("server", lambda a: api.person(a.get("email") or "")),
	"people": ("server", lambda a: api.people()),
	"needs": ("server", lambda a: desk.needs(a.get("user") or "", a.get("count") or 0)),
	"forget": ("server", lambda a: connect.forgotten()),
	"rotate": ("server", lambda a: connect.rotate()),
	"rotate_confirm": ("server", lambda a: connect.rotate_confirm()),
	"whoami": ("server", lambda a: tokens.whoami()),
	"calls": ("server", lambda a: chain.head(a.get("count") or 0)),
	"made": ("server", lambda a: made()),
	"close": ("server", lambda a: moving.close(a.get("count") or 0)),
	"open": ("server", lambda a: moving.reopen()),
	"code": ("page", lambda a: tokens.code(a.get("challenge") or "")),
	"assertion": ("page", lambda a: desk.assertion()),
}


@api.opened
def run(do="", user="", email="", count=0, challenge=""):
	"""The site's link to Caffyne, one step at a time."""
	found = DOES.get(str(do or ""))
	if not found:
		refuse(Unsaid, needs="do", one_of=list(DOES))
	who, does = found
	if who == "page" and api.from_server():
		refuse(RoutineBound, what="own_page")
	return does({"user": user, "email": email, "count": count, "challenge": challenge})


def made():
	"""Caffyne made this site: its person may sign in with Caffyne."""
	api.from_platform()
	if not settings.made():
		settings.save(made="1")
	return {"made": True}
