# Caffyne Connect

*Your ERP on autopilot.*

Caffyne Connect links a Frappe / ERPNext site to [Caffyne](https://app.caffyne.ai), so the people who work in it can
use it through Caffyne: ask questions about their data, prepare and change records, send emails and set up routines.
Caffyne always acts as the person using it, with that person's own permissions on the site.

The app is installed once per site. A System Manager then connects the site from its Caffyne page, by signing in to
Caffyne, or with a connection code Caffyne issues for it. No command line is needed for that step, on Frappe Cloud or on your own servers.

## Contents

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Installation](#installation)
  - [Frappe Cloud](#frappe-cloud)
  - [Self-hosted bench](#self-hosted-bench)
  - [Docker (frappe_docker)](#docker-frappe_docker)
  - [Other hosting providers](#other-hosting-providers)
- [After installing: connect the site](#after-installing-connect-the-site)
- [Using Caffyne inside the desk](#using-caffyne-inside-the-desk)
- [API](#api)
- [Configuration](#configuration)
- [Data and security](#data-and-security)
- [Upgrading](#upgrading)
- [Uninstalling](#uninstalling)
- [Troubleshooting](#troubleshooting)
- [For maintainers](#for-maintainers)
- [Support](#support)
- [License](#license)

## What it does

- **Shows the site inside Caffyne.** The site can be framed by Caffyne's address and by no other site. People see
  the site's own forms and lists inside Caffyne and can watch changes being made there.
- **Works as each person.** Caffyne acts for each person as their existing user on the site, with a short-lived token the
  site gives them. No users, passwords or roles are created or changed.
- **Works within each person's permissions.** Reads and changes go through the site's own permission checks, forms,
  workflows and validations. Changes are made only with the person's approval in Caffyne, or within the level of
  changes they have approved in advance.
- **Runs routines.** A routine is a task a person sets up in Caffyne to run on a schedule or when a record changes.
  It runs as that person. Routines can only read until a System Manager allows them to create records on the site.
- **Adds a Caffyne page to the desk,** where a System Manager connects the site, sees the connection status and the
  installed version, and decides whether routines may create records.

## Requirements

| | |
|---|---|
| Frappe Framework | Version 15 or 16 |
| ERPNext | Version 15 or 16 (recommended; the app does not require it) |
| Site address | A public `https://` address that Caffyne can reach |
| Background jobs | Workers and the scheduler running (the default in production setups and on Frappe Cloud) |
| Database | MariaDB |
| Permissions to install | Bench access on your server, or a private bench group on Frappe Cloud |

The site must be served over HTTPS; Caffyne only connects to `https://` addresses.

## Installation

Choose the section that matches how your site is hosted. Each section is complete on its own. The app is at
https://github.com/caffyne-ai/caffyne-connect, branch `main`, for Frappe 15 and 16. In the commands, replace
`<your-site>` with your site's name, for example `erp.example.com`.

### Frappe Cloud

Frappe Cloud installs apps that are not in its Marketplace only on **private bench groups**. If your site is on a
shared bench, create a private bench group and move the site to it first (see Frappe Cloud's documentation on bench
groups).

**Before you start:** the Frappe Cloud account that owns the bench group.

1. **Add the app to the bench group.**
   1. Open your bench group's dashboard and go to the **Apps** tab.
   2. Click **Add App**, then **Add from GitHub**.
   3. If asked, click **Connect To GitHub** and allow Frappe Cloud to access the repository.
   4. Choose the repository `caffyne-ai/caffyne-connect` and the branch `main`.
   5. Click **Validate App**, then **Add app**. The app is now listed on the Apps tab but is not deployed yet.
2. **Deploy the bench group.** Click **Update Available**, select your site, and deploy and update. Wait for the
   deploy to finish.
3. **Install the app on the site.** Open your site's dashboard, go to its **Apps** tab, click **Install App** and
   choose Caffyne Connect.
4. **Check the installation.** Sign in to the site as a System Manager and open `https://<your-site>/app/caffyne`.
   You should see the **Connect to Caffyne** page.
5. **Connect the site** as described in [After installing](#after-installing-connect-the-site).

**Upgrading on Frappe Cloud:** when a new version is published on the branch, open the bench group's dashboard,
click **Update Available**, select your site, and deploy and update. Frappe Cloud runs the migration for you.

Frappe Cloud checks the app's declared Frappe version when you add it. Caffyne Connect declares Frappe 15 or later,
so it is accepted on bench groups running version 15 or 16.

### Self-hosted bench

**Before you start:** shell access to the server as the user that owns the bench (often `frappe`), and a site
already served over HTTPS.

1. **Get the app** into the bench:

   ```bash
   cd ~/frappe-bench
   bench get-app https://github.com/caffyne-ai/caffyne-connect --branch main
   ```

   This downloads the app, installs its Python package and builds its assets.

2. **Install it on your site** and run the migration, which creates the app's tables:

   ```bash
   bench --site <your-site> install-app caffyne_connect
   bench --site <your-site> migrate
   ```

   On a bench with several sites, repeat this for each site you want to connect.

3. **Restart** so the web workers load the app:

   ```bash
   bench restart
   ```

   `bench restart` restarts the processes through supervisor or systemd, whichever your production setup uses
   (`bench setup production`). If you manage the processes yourself, restart the web, worker and scheduler
   processes instead, for example `sudo supervisorctl restart all`.

4. **Check the installation:**

   ```bash
   bench --site <your-site> list-apps
   bench --site <your-site> scheduler status
   ```

   `caffyne_connect` should be listed and the scheduler should be enabled. If it is not, run
   `bench --site <your-site> enable-scheduler`. Then sign in as a System Manager and open
   `https://<your-site>/app/caffyne`; you should see the **Connect to Caffyne** page.

5. **Connect the site** as described in [After installing](#after-installing-connect-the-site).

**Upgrading a self-hosted bench:**

```bash
cd ~/frappe-bench
bench update --apps caffyne_connect
bench restart
```

`bench update --apps caffyne_connect` pulls the new version, rebuilds assets and migrates every site on the bench.
If you prefer to update the app on its own without touching other apps:

```bash
cd ~/frappe-bench/apps/caffyne_connect && git pull && cd ~/frappe-bench
bench build --app caffyne_connect
bench --site <your-site> migrate
bench restart
```

### Docker (frappe_docker)

With [frappe_docker](https://github.com/frappe/frappe_docker), apps are part of the container image. Changes made
with `bench get-app` inside a running container are lost when the container is recreated, so the app is added by
building a custom image. These steps follow frappe_docker's own build guide
(`docs/02-setup/02-build-setup.md`); check it for the options that apply to your setup.

**Before you start:** Docker with BuildKit, a clone of frappe_docker, and the compose setup you already use (or
the one from frappe_docker's setup guide).

1. **List the apps for the image.** Create `apps.json` in the frappe_docker folder, with ERPNext, Caffyne Connect
   and any other apps your sites use:

   ```json
   [
     { "url": "https://github.com/frappe/erpnext", "branch": "version-16" },
     { "url": "https://github.com/caffyne-ai/caffyne-connect", "branch": "main" }
   ]
   ```

   For Frappe 15, use `version-15` for Frappe and ERPNext. Caffyne Connect's `main` works with both.

2. **Build the image.** frappe_docker reads `apps.json` as a build secret:

   ```bash
   docker build \
     --build-arg=FRAPPE_PATH=https://github.com/frappe/frappe \
     --build-arg=FRAPPE_BRANCH=version-16 \
     --secret=id=apps_json,src=apps.json \
     --tag=custom:16 \
     --file=images/layered/Containerfile .
   ```

3. **Use the image.** Set `CUSTOM_IMAGE=custom`, `CUSTOM_TAG=16` and `PULL_POLICY=missing` in your env file,
   regenerate your compose file as frappe_docker's guide describes, and start the stack:

   ```bash
   docker compose -p frappe -f compose.custom.yaml up -d
   ```

   Replace `frappe` with your compose project name if it is different.

4. **Install the app on your site** in the backend container:

   ```bash
   docker compose -p frappe exec backend bench --site <your-site> install-app caffyne_connect
   docker compose -p frappe exec backend bench --site <your-site> migrate
   ```

5. **Check the installation:**

   ```bash
   docker compose -p frappe exec backend bench --site <your-site> list-apps
   ```

   Then sign in as a System Manager and open `https://<your-site>/app/caffyne`.

6. **Connect the site** as described in [After installing](#after-installing-connect-the-site).

**If your containers are already running** with an image that does not include Caffyne Connect, follow steps 1 to 4:
build a new image that includes it, recreate the containers with `up -d`, then install the app on the site. Your
sites and their data are kept in volumes and are not affected by replacing the image.

**Upgrading with Docker:** build the image again (step 2, with a new tag), point your env file at the new tag,
recreate the containers with `up -d`, and migrate the site:

```bash
docker compose -p frappe exec backend bench --site <your-site> migrate
```

### Other hosting providers

- **Providers that give you SSH or bench access** (a VPS, or managed hosting with a shell): follow
  [Self-hosted bench](#self-hosted-bench).
- **Providers that manage the bench for you without shell access:** ask the provider to install the app from
  https://github.com/caffyne-ai/caffyne-connect (branch `main`) on your site. Connecting the site afterwards is
  done in the browser and needs no further help from the provider.

## After installing: connect the site

Connecting needs a System Manager on the site and an account in Caffyne (you can create one while connecting).

### Connect by signing in to Caffyne

1. **On the site,** sign in as a System Manager and open the Caffyne page: choose **Caffyne** on the apps screen
   (`/apps`), or go to `https://<your-site>/app/caffyne`. On Frappe 16 this address opens under `/desk`.
2. Click **Connect to Caffyne**. A Caffyne window opens. Sign in, or create an account.
3. Choose the organisation the site joins (one you own or administer), or a new one, and click **Connect** to confirm
   "Connect <your-site> to <organisation>?".
4. The window closes and the page shows **Connected**, with when Caffyne last used the site.

You can also start in Caffyne: add your site by its address, and when Caffyne sees the app installed, click **Open
your site to finish connecting**. Your site's Caffyne page opens, sends you to Caffyne to confirm, and comes back
connected.

After you confirm, the site's server claims the connection from Caffyne directly, over HTTPS, with a one-time code
valid for five minutes. The secret key the site shares with Caffyne never passes through the browser. Each connection
is recorded in the organisation's log in Caffyne.

The site's server must be able to make HTTPS requests to Caffyne for this. If it cannot (a firewall that blocks
outgoing connections), use a connection code.

### Connect with a connection code

1. **In Caffyne,** add your site by its `https://` address and choose **Use a connection code instead**. Caffyne shows a
   connection code that starts with `caffyne-`. Copy the whole code. It contains the secret key the site will share
   with Caffyne, so treat it like a password and paste it only on your site.
2. **On the site,** open the Caffyne page as a System Manager and click **Have a connection code?**.
3. Paste the code and click **Connect with this code**.
4. The page shows **Connecting** until Caffyne reaches the site, then **Connected**. The page updates by itself.

### Who can connect, and connecting again

Other users can open the page to see the status, but only a System Manager can connect the site or change its
settings. In Caffyne, only an owner or admin of an organisation can connect a site to it.

To connect again (for example after the site was disconnected in Caffyne), open the Caffyne page and click **Connect
again**, then connect by signing in or with a new code.

People use Caffyne with their existing accounts on the site: a person can be signed in only if an enabled
user with the same email address exists and is a desk user (System User). Website and portal users cannot
use Caffyne with the site.

## Using Caffyne inside the desk

Once the site is connected, Caffyne's chat can also be opened inside the site's desk. An administrator gives a user the
**Caffyne User** role (User → Roles); this role grants no permission on any document. Users with the role see Caffyne
among the desk's own controls: on version 16 a **Caffyne** row in the sidebar after Search, Notification and Flow (and
in the dock when the dock holds those), on version 15 a button in the top bar before the notifications. It
opens the chat in a panel beside the page they are on; **Ctrl+Shift+E** (**⌘⇧E** on a Mac) opens and closes it from
anywhere in the desk, including from inside the chat. It is the same chat as in Caffyne: the same conversations and
approval level, and what Caffyne does on screen happens on the desk page.

The row appears at once on the Caffyne page where the site is connected, without reloading, for a user who holds the
role. Anywhere else, a change in who may use Caffyne (the role given or removed, the site connected or not) shows on
the user's next load of the desk.

The panel is resized by dragging its left edge; double-clicking the edge returns it to its default width. Only one
side panel is open at a time: opening Caffyne closes Frappe's Flow panel, and opening Flow closes Caffyne's.

The Caffyne row shows, as the notifications show theirs, how many things wait on the user in this site's
organisation: chats waiting on their answer and routine runs waiting on them. A dot means a reply finished while the
panel was closed; it clears when the panel is opened.

When the count goes up while the panel is closed in every tab, the desk plays Caffyne's soft two-note tone, once
however many desk tabs are open. It follows the user's **Mute Sounds** setting, and the browser may hold it back on a
tab that has not been used yet.

The first time, the panel asks the user to sign in to Caffyne once, in a separate window. The Caffyne account must use
the same email address as the user on the site and belong to the organisation that connected this site. After that the
panel signs in by itself.

Access ends at once, with "You don't have access to Caffyne here", when the user signs out of the site, loses the role,
is disabled on the site, is removed from the Caffyne organisation, or has their Caffyne account deactivated. Only the
connected site's own address may show the panel's page. Every sign-in and refusal is recorded in the organisation's
log in Caffyne.

### What was done through Caffyne

Everyone who opens a record sees what was done on it through Caffyne, whoever did it. In the record's **Activity**,
Caffyne's small C stands in place of the dot (or the icon) on each line done through Caffyne: its creation, a change,
a submit or cancel, a comment, an email, an assignment, an attachment. Hovering it says "Done through Caffyne".
ERPNext's own words on the line are unchanged. In the form's sidebar, the same C follows the name in **Created by**
and **Last edited by** when that creation or that last edit was through Caffyne. The C follows the desk's light or
dark theme.

## API

The app's calls are specified in [`caffyne_connect/openapi.json`](caffyne_connect/openapi.json) (OpenAPI 3.1). Each is
a Frappe whitelisted method at `/api/method/caffyne_connect.<module>.<method>`, and each is one of Frappe's own
operations, made as the person it is for:

| Call | Method | What it does |
|---|---|---|
| `connection` | `caffyne_connect.connection.run` | The site's connection to Caffyne: status, key rotation, disconnecting |
| `routine` | `caffyne_connect.routine.run` | A published routine's grant on this site, and what it watches |
| `kernel` | `caffyne_connect.kernel.run` | A batch of commands (reads, and writes all or none), each answered as data |

`kernel` takes a list of commands in order: reads (`get`, `list`, `count`, `named`, `meta`, `report`, `code`, `job`,
`rights`, `deleted`, `new`, `mapped`, `transitions`, `links`, `came_from`, `picture`, `address`, `definitions`,
`printable`, `mail_preview`, `sheet`, `template`, `imported`, `most_kept`, `modules`, `desk`, `sizes`, `file`,
`attachment`, and `call` of a method marked read-only) and writes (`make`, `change`, `submit`, `cancel`, `delete`,
`move`, `rename`, `comment`, `tag`, `assign`, `share`, `follow`, `attach`, and `call` of any other method). Four commit
on their own, once per key, each the only command of its batch: `mail` sends an approved email as the person,
`keep_sheet` keeps an uploaded sheet as the person's private file, `import` adds rows to a list with Frappe's Data
Import, and `file_opened` records a file the person read in the site's Access Log. A batch of reads runs in one
read-only transaction and each command answers on its own. A batch with any write runs in one transaction, all of it or none,
with every check of the write path. A command can use an earlier one's answer: `{"from": 0, "path": ["name"]}`, or
`{"from": 0, "column": "name"}` for the values of a list's column. Each answer is data: the values, the site's own
messages, and for a refusal the kind of error, its cause and which command it was. A batch holds at most 50 commands
(500 as a background job), a list at most 20,000 rows and an answer at most 5 MB; reads stop taking commands after 20
seconds. When a limit is reached the answer says which commands it left out.

The app's other methods serve its own pages: `api.config` (what the page loader needs: Caffyne's address and the keys
that check its code's signature), `act.page_call` (a server call the page sends while Caffyne works on it, judged as a
read or a change before it goes), `settings.*`, `access.*`, `tools.*` and `raven.*` (the Caffyne page a System Manager
connects and configures from), `desk.mine` (the desk panel), `through.of` (the marks on a record's Activity) and
`caffyne_routine_grant.revoke` (a System Manager revoking a routine's grant). Two serve other systems:
`access.evaluation` answers an access question by the site's Caffyne access rules, in the shape of the
[AuthZEN Authorization API](https://openid.net/wg/authzen/specifications/), and `chain.verify` tells a System Manager
whether the record of Caffyne's calls is as it was written.

Two of the app's own methods are reached through `kernel`'s `call` by their path (`caffyne_connect.<module>.<method>`),
after the same check: `routine.moved` (who moved some records through a workflow) and `raven.reply` (Caffyne's answer
in a Raven channel, for the person who asked, in a channel they belong to).

A record made from another starts as Frappe's own `make_mapped_doc` makes it (the kernel's `mapped`, in a read-only
transaction); what a form's Create menu makes is the `ways` beside its `offers` (the kernel's `code` with `what:
"offers"`); what a method takes is `code` with `what: "kind"`. A routine's changes (make, change, submit, assign, comment) are a `kernel` batch; assigning
is Frappe's `assign_to.add` and commenting its `add_comment`, both as the person.

Every call accepts either the person's own session (a desk page, with Frappe's CSRF token on a POST) or a request
from Caffyne's servers carrying the site key (`X-Caffyne-Site-Key`) together with a grant to act as a person
(`X-Caffyne-Grant`) or a routine's grant (`X-Caffyne-Routine`). Both pass through the same check, and then through
the site's own permission checks as that person.

A write runs once, in one transaction: all of it or none, rolled back on any failure, and what was saved is read back.
A `kernel` `call` of a method its developer marked `@frappe.read_only()` runs at once in a read-only transaction; every
other method is a change. A `kernel` batch that writes accepts an `Idempotency-Key` header: the same request sent
again with the same key returns the first result and does nothing twice, and `check` reports whether the key's write
took place. Results are in Frappe's `message`; an error keeps Frappe's response body and adds
[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details under `problem`.

Every read is made as the person, with Frappe's own checks (`frappe.get_list`, `frappe.has_permission`, field levels):
nothing is read past them. Where your site keeps something from that person (the people of the site and their
addresses, the company's holidays, deleted records, the sending email account), they are told it is not available to
them. What a customer or supplier owes is what that party's own form shows the person as it loads (the kernel's `get` with
`onload`: ERPNext's dashboard, shown only to someone who may read the party's invoices).

### Giving Caffyne your app's tools

Another app on the site can give Caffyne tools of its own, listed in that app's `hooks.py` under `caffyne_tools`:

```python
caffyne_tools = [
    {
        "name": "overdue_by_customer",                 # lowercase letters, digits and _, unique in the app
        "method": "my_app.api.overdue_by_customer",    # a whitelisted function
        "description": "Overdue invoices of one customer, oldest first.",
        "input_schema": {"type": "object", "properties": {"customer": {"type": "string"}}, "required": ["customer"]},
        "effects": ["read"],                           # any of read, write, submit, cancel, delete
        "doctypes": ["Sales Invoice"],                 # the document types it reads or changes
    },
]
```

A System Manager turns each app's tools on in the Caffyne page. A tool runs as the person who asked, through their
approval mode; one whose only effect is `read` runs at once, read-only.

## Configuration

All settings are on the Caffyne page and can be changed only by a System Manager.

| Setting | Default | What it controls |
|---|---|---|
| Connection | (none) | Which Caffyne the site is connected to, and the secret key it shares with Caffyne. Set by **Connect to Caffyne** or a connection code |
| Routines can create Drafts | Off | When off, routines can only read. When on, a routine can create and change records as the person who set it up, within that person's permissions; it submits only if that person allows it |

**Connect to Caffyne** goes to Caffyne at https://app.caffyne.ai. A site that must use another Caffyne address (for example a
development setup) sets it in its site configuration: `bench --site <your-site> set-config caffyne_url <address>`.
Once a site is connected, it keeps the address it is connected to.

One site setting also affects what Caffyne can do: calculations that Caffyne runs on the site use Frappe's
server-script sandbox, so they are available only when server scripts are enabled on the site
(`bench set-config -g server_script_enabled 1` on a self-hosted bench). Everything else works without it.

## Data and security

This section describes what the app does on your site. How Caffyne itself processes and stores data is described
in Caffyne's privacy policy (https://caffyne.ai/privacy).

### Who Caffyne acts as

- **Signing in.** Caffyne acts for a person only after the site has signed them in, with a short-lived token the site
  gives them. Only an existing, enabled desk user is signed in, never Administrator or Guest. No user, password or role
  is created.
- **Requests from Caffyne's servers** (used for routines and for describing the site) must carry the site's secret
  key in the `X-Caffyne-Site-Key` header; a request without the right key is refused before anything runs. Requests that read or change records then switch to the person they are made for,
  and are refused if that person is not an enabled desk user. All of the site's permission checks apply: role
  permissions, user permissions, sharing and permission rules.
- **This app's methods** can be called only by desk users, and changing its settings only by a System Manager.
  Portal and website users are refused. Three are open to anyone, by design and with nothing to act on: the two
  steps of signing in with Caffyne, and the page loader's public settings (Caffyne's address and the public keys that
  check its code).

### What leaves the site

Before the site is connected, the app sends only:

- **An install or update notice.** After the app is installed or migrated, a background job sends the site's address
  to Caffyne. It is retried for up to a week until answered.
- **A daily release check.** The site asks Caffyne which Caffyne Connect release is current, giving its installed
  version and Frappe's major version. A newer release is shown to System Managers on the Caffyne page.
- **The connection claim,** when a System Manager connects by signing in: the one-time code, the verifier and the
  site's address, sent to Caffyne over HTTPS.

Once connected:

- **While a person uses Caffyne,** the site's pages are shown inside Caffyne and the data the person works with is
  sent to Caffyne through their browser session. It is limited to what that person can see on the site.
- **Site information** that Caffyne requests with the secret key: the installed apps with their versions, the
  default company, the time zone, the list of desk users (email, full name, whether enabled, assigned roles) so a
  System Manager can choose in Caffyne who may use it, and counts of records by type for an overview of how the site
  is used.
- **Routines** read and change records as the person who set them up, through the same permission checks.
- **Change events for routines.** When a published routine watches a document type, each save of a document of
  that type is written to an outbox table on the site in the same transaction, and sent to Caffyne after the
  commit. An event contains the document type and name, the event, the time, and the document's field values at
  that moment (plain fields only: no child tables, no password fields, and no text longer than 2,000 characters).
  Events are sent over HTTPS, signed with the site's secret key. Undelivered events are retried by the scheduler and
  deleted after 7 days. Document types that no routine watches produce no events. While routines watch the site, a
  small heartbeat is sent each minute behind the events.
- **Emails** that a person approves in Caffyne are sent by the site itself, through its own email account, and
  recorded on the document as the site records any email.

### What is stored on the site

| What | Where |
|---|---|
| The secret key shared with Caffyne | Frappe's encrypted password store (`__Auth`, doctype `Caffyne Connect`); never sent to a browser |
| Caffyne's address, connection date, the routines setting, the latest known app version, when Caffyne last called | Site-wide defaults (`tabDefaultValue`, parent `__global`, keys starting with `caffyne_`) |
| While connecting by signing in: the state and verifier for the System Manager who started it | The site's cache, for at most ten minutes, removed when used |
| The document types routines watch and Caffyne's delivery address | Site-wide default `caffyne_watched` |
| Change events waiting to be sent | Table `__caffyne_outbox` (deleted once delivered, or after 7 days) |
| Keys that make each approved change happen only once, with a short summary of what was done (document names and states, never the data read) | Table `__caffyne_kept` (deleted after 75 days) |
| A record of each call Caffyne made with the site key: when, which method, as whom, whether it was allowed, from which address | The **Caffyne Call** list, readable by System Managers (deleted after 90 days) |
| What each published routine may do on the site, and as whom | The **Caffyne Routine Grant** list, where a System Manager can revoke a routine's grant |
| What was done through Caffyne: each document written (with the time it left on it) and the record it is about | Table `__caffyne_through`, kept as long as the record's history; it holds no field values |
| The tokens the site gave people for Caffyne, as hashes, with the user, the key each is bound to and the session behind it | Table `__caffyne_tokens` (revoked when the person signs out or loses access, removed a day later) |

### In the browser

- Once connected, the site sends a `Content-Security-Policy: frame-ancestors 'self' <Caffyne's address>` header, so
  it can be framed only by itself and by Caffyne. An existing `frame-ancestors` directive set by the site is left
  unchanged.
- Once connected, over HTTPS, the site sets its cookies as `SameSite=None; Secure; Partitioned`: the site framed in
  Caffyne and the site opened directly keep separate sessions. Requests that change data still require Frappe's CSRF
  token.
- A small loader script (`public/js/loader.js`) is included on every page. When the page is not inside a frame it
  does nothing. Inside Caffyne's frame, it accepts code only from the Caffyne address the site is connected to and
  only from the enclosing window, and runs it in the page. That code works in the page with the person's own
  session, as the person would.

### Safeguards on changes

- Changes go through the site's own methods: the form's save, submit and cancel, a document's own actions and
  workflow transitions.
- A document under a workflow changes state only through a workflow transition, as on its form.
- A method runs without the person's approval only when its developer marked it `@frappe.read_only()`; it runs in a
  read-only transaction, and one that tries to write is refused with nothing saved. Every other call and every write
  runs once, as one transaction, and is rolled back whole on any failure.
- A routine's Try runs its steps in a transaction that is always rolled back. During a Try, outgoing connections
  (email, webhooks, HTTP calls) are blocked and nothing is queued, written to files, or written to the cache.
- Approved changes carry a unique key, so each is applied once even if the request is retried.
- When a person has set an approval level in advance (for example, drafts only), nothing beyond that level is
  written.
- Caffyne can read the source code of the site's installed apps, and server and client scripts the person is
  permitted to read, to explain how the site behaves. Configuration files and files that may hold secrets
  (`site_config.json`, `.env`, keys) are never read.

### How the app hooks into Frappe

For reviewers, the points where the app attaches to Frappe:

- `hooks.py`: a `before_request` and `after_request` hook (permission checks for Caffyne's requests, the framing
  header and cookies, the page loader), a `before_job` hook (applies a request's approval level to jobs it queued),
  `doc_events` handlers for all document types (one returns immediately for types no routine watches; one keeps a
  write made while Caffyne acts and returns immediately otherwise; a form's `onload` is given what was done on its
  record through Caffyne), scheduled jobs
  (event redelivery and the install notice, while either is waiting; the heartbeat each minute while routines watch
  the site; daily, the removal of expired keys and old call records and the release check), `after_install` and
  `after_migrate` (create the app's tables and the Caffyne User role, and send the install notice),
  `before_uninstall` (removes the role when no user holds it, and the connection), and `desk.js` in
  `app_include_js` (the Caffyne button and panel; it does nothing for users without the role or on a site that is
  not connected), and `through.js` in `app_include_js` (the mark on Activity lines and in the form sidebar, drawn
  after Frappe's own timeline and sidebar).
- To enforce approval levels, count writes and contain trials, the app wraps a small number of Frappe and library
  functions once per process: document insert and update, database `set_value` and SQL execution, document
  deletion, the job queue's enqueue, child-table updates, and, for trials, outgoing connections (sockets, SMTP,
  Redis writes, SQLite and file writes through a Python audit hook). The wrappers act only while a Caffyne request
  or trial is running in that request; all other requests behave exactly as without the app.

## Upgrading

The Caffyne page shows the installed version in its footer and offers an update when Caffyne reports a newer one.
Upgrade with the steps for your hosting:

- [Frappe Cloud](#frappe-cloud): deploy the bench group again (**Update Available**).
- [Self-hosted bench](#self-hosted-bench): `bench update --apps caffyne_connect`, then `bench restart`.
- [Docker](#docker-frappe_docker): build a new image, recreate the containers, migrate the site.

On a bench that keeps one cache for several sites, clear each site's cached hooks (`app_hooks`) after installing,
before restarting its web workers, so every site reads the new hooks.

Upgrades keep the connection and settings.

Some updates to Caffyne require a newer Caffyne Connect. In that case pasting a new code shows: "This connection
code is for a newer Caffyne Connect. Update it on this site, then paste the code again."

## Uninstalling

1. In Caffyne, remove the site, so Caffyne stops calling it.
2. Remove the app from the site:

   ```bash
   bench --site <your-site> uninstall-app caffyne_connect
   ```

   On Frappe Cloud, use the site's **Apps** tab to uninstall it. With Docker, run the command in the backend
   container.

3. Remove the app from the bench if no other site uses it: `bench remove-app caffyne_connect` (on Frappe Cloud,
   remove it from the bench group's Apps tab; with Docker, build an image without it).

Uninstalling removes everything the app added to the site: its Caffyne page, report, module and document types,
the Caffyne User role (and its assignment to users, who keep their other roles), its scheduled jobs, the four tables
described in [What is stored on the site](#what-is-stored-on-the-site), and the connection: the secret key, the
sign-in client and the site-wide `caffyne_` settings. Your own documents and users are not touched.

## Troubleshooting

**"Only a System Manager can connect this site. Ask one to open this page."**
The signed-in user does not have the System Manager role. Ask a System Manager to connect the site.

**The Caffyne window does not open.**
The browser blocked it. Allow pop-ups for the site, then click **Connect to Caffyne** again. The page says so when
this happens: "Your browser blocked the Caffyne window."

**"Connecting to Caffyne needs this site to be opened over a secure (https) connection."**
The Caffyne page was opened over plain HTTP. Open the site at its `https://` address. Caffyne connects only to sites it
can reach securely.

**"Open this page from the site's own address, then try again."**
The browser reported a different address from the one the site was reached at. Open the Caffyne page directly at the
site's address (not through another domain or a link that frames it).

**"This connection was not started here, or it has run out. Start again."**
The confirmation in Caffyne took more than ten minutes, was finished in another browser or by another user, or the
page was reloaded with an old link. Click **Connect to Caffyne** again.

**"This connection was not finished in time. Start again from this page." or "Caffyne did not accept this connection."**
The one-time code expired (after five minutes) or was already used. Click **Connect to Caffyne** again.

**"Caffyne could not be reached from this site's server."**
The site's server cannot make HTTPS requests to Caffyne (a firewall, a proxy for outgoing connections, or DNS). Allow
outgoing HTTPS to Caffyne, or connect with a connection code instead.

**"That is not a connection code from Caffyne." or "The connection code is not whole."**
The code was not copied completely. Copy the whole code from Caffyne (it starts with `caffyne-`) and paste it again.
Line breaks and spaces added while copying are ignored.

**"This connection code is for a newer Caffyne Connect. Update it on this site, then paste the code again."**
The installed version is older than the code requires. [Upgrade](#upgrading) the app, then paste the code again.

**The page stays on "Connecting".**
Caffyne has not been able to reach the site. Check that the address you entered in Caffyne is the site's public
`https://` address, that the site answers from the internet (a firewall or IP allow-list may block Caffyne), and
that the code was pasted on the same site you added in Caffyne.

**Caffyne cannot sign people in, or the site does not appear inside Caffyne.**
- The site must be served over HTTPS. If HTTPS is handled by a proxy or load balancer in front of the site, make
  sure the proxy sends `X-Forwarded-Proto: https`.
- "That sign-in has run out. Try again." The sign-in took too long; try again. If this happens every time, the
  server's clock is probably wrong; keep it synchronised (NTP).
- A person without an enabled desk user with the same email address cannot be signed in. Create or enable their
  user on the site.
- If a proxy in front of the site sets its own `Content-Security-Policy` with a `frame-ancestors` directive, browsers
  will not show the site inside Caffyne. Add Caffyne's address to that directive, or let the site set it.

**"Routines may not make records on this site. A System Manager can allow it on the site's Caffyne page."**
A routine tried to create or change a record while **Routines can create Drafts** is off. Turn it on if routines
should create records.

**Routines do not start when records change.**
Check that the site's background workers and scheduler are running (`bench --site <your-site> scheduler status`).
Events are sent by a background job after each save and retried by the scheduler.

**Calculations are not available.**
Server scripts are disabled on the site. See [Configuration](#configuration).

## For maintainers

This repository holds the app as it is installed on a site. Each release is one commit here, tagged with its version,
and described in [CHANGELOG.md](CHANGELOG.md). The app's tests are kept and run separately, against Frappe 15 and 16.

`code-check/` holds the readable source of `caffyne_connect/public/js/code-check.js`, which checks Caffyne's signature on
its code before a page runs it. `npm ci && npm run build` in that folder rebuilds the same file, byte for byte.

Each release is checked by installing it the way a site does: `bench get-app` from this repository, `bench build --app
caffyne_connect`, `pip check`, then installing it on a new site with ERPNext, migrating and uninstalling, on Frappe 15
and Frappe 16.

## Support

For help with installation or connection, contact support@caffyne.ai. When you report a problem, include your
Frappe and ERPNext versions, the Caffyne Connect version shown on the Caffyne page, and the exact message you see.

To report a security issue, write to security@caffyne.ai.

## License

Copyright (c) 2026 Negentropy Solutions LLC.

Caffyne Connect is licensed under the GNU Affero General Public License v3.0. See [LICENSE](LICENSE).

The bundled Instrument Sans font files (`caffyne_connect/public/fonts`) are licensed under the SIL Open Font License
1.1, Copyright 2022 The Instrument Sans Project Authors.
