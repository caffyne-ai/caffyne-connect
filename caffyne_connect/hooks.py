from caffyne_connect.assets import versioned as _versioned

app_name = "caffyne_connect"
app_title = "Caffyne Connect"
app_publisher = "Caffyne"
app_description = "Connects this site to Caffyne."
app_license = "agpl-3.0"

# The app's tile on the apps screen, shown only to the desk users it is for.
add_to_apps_screen = [{"name": "caffyne_connect", "logo": "/assets/caffyne_connect/images/caffyne-app.png", "title": "Caffyne", "route": "/app/caffyne",
	"has_permission": "caffyne_connect.desk.on_apps_screen"}]

# The loader, the Caffyne panel for Caffyne Users, and the mark on what was done through Caffyne, for everyone.
app_include_js = [_versioned("js/loader.js"), _versioned("js/desk.js"), _versioned("js/through.js")]
web_include_js = [_versioned("js/loader.js")]
# The Caffyne mark as a desk icon.
app_include_icons = ["/assets/caffyne_connect/icons/caffyne.svg"]
after_request = ["caffyne_connect.ends.request_ended", "caffyne_connect.api.inside_caffyne", "caffyne_connect.api.on_every_page", "caffyne_connect.act.wrote_said"]
before_request = ["caffyne_connect.api.only_the_people_who_work_here"]
auth_hooks = ["caffyne_connect.tokens.on_auth"]
on_logout = ["caffyne_connect.tokens.signed_out"]
# Caffyne's password page on a site Caffyne made.
page_renderer = ["caffyne_connect.set_password.SetPassword"]
before_job = ["caffyne_connect.act.bound_in_job"]


extend_bootinfo = ["caffyne_connect.boot.add"]


# Saves of watched DocTypes go to the outbox (push.py).
# What was done through Caffyne is kept, and shown on each record's form (through.py).
doc_events = {"*": {**{e: "caffyne_connect.push.on_event" for e in ("after_insert", "on_update", "on_update_after_submit", "on_submit", "on_cancel", "on_trash")},
		"on_change": ["caffyne_connect.push.on_event", "caffyne_connect.through.kept"], "onload": "caffyne_connect.through.onload", "after_rename": "caffyne_connect.through.renamed"},
	"User": {"before_validate": "caffyne_connect.rights.login_kept", "on_update": "caffyne_connect.tokens.user_changed", "on_trash": "caffyne_connect.tokens.user_changed"},
	"Custom DocPerm": {"before_insert": "caffyne_connect.rights.standard_first"},
	"Custom Role": {"before_insert": "caffyne_connect.rights.standard_roles_first"},
	"OAuth Authorization Code": {"before_insert": "caffyne_connect.tokens.code_made"},
	"OAuth Bearer Token": {"before_insert": "caffyne_connect.tokens.bearer_made", "on_update": "caffyne_connect.tokens.bearer_changed"},
	"Raven Message": {"after_insert": "caffyne_connect.raven.heard"}}
scheduler_events = {"all": ["caffyne_connect.push.retry", "caffyne_connect.hello.retry", "caffyne_connect.tokens.sweep"], "daily": ["caffyne_connect.kept.prune", "caffyne_connect.calls.prune", "caffyne_connect.release.check"], "cron": {"* * * * *": ["caffyne_connect.push.beat"]}}

after_migrate = ["caffyne_connect.push.ensure_table", "caffyne_connect.kept.ensure", "caffyne_connect.through.ensure", "caffyne_connect.tokens.migrated", "caffyne_connect.desk.ensure_role", "caffyne_connect.settings.ensure_encryption_key", "caffyne_connect.hello.installed", "caffyne_connect.release.soon"]
after_install = ["caffyne_connect.push.ensure_table", "caffyne_connect.kept.ensure", "caffyne_connect.through.ensure", "caffyne_connect.tokens.ensure_table", "caffyne_connect.desk.ensure_role", "caffyne_connect.settings.ensure_encryption_key", "caffyne_connect.hello.installed"]
before_uninstall = ["caffyne_connect.desk.drop_role", "caffyne_connect.connect.uninstalled"]
# Keeps the connector's cache keys through a full clear_cache.
persistent_cache_keys = ["caffyne*"]
