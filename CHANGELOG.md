# Changelog

Each release of Caffyne Connect, newest first. The version is the one shown on the site's Caffyne page.

On a bench that keeps one cache for several sites, clear each site's cached hooks (`app_hooks`) after installing any
release, before restarting its web workers (see Upgrading in the README).

## 0.14.12

- Asking a background job how it stands can wait, up to 8 seconds, until the job ends or its count of records made
  moves, so a job is followed without a pause between asks.

## 0.14.11

- A batch that makes a record and names it in a later change of another record shown first goes in one call: the
  check against the version shown no longer reads the change's values before the record is made.

## 0.14.10

- A new read, `named_whole`: the records a message names whole by a name or title of two or more words, among the
  kinds the site's global search lists that the person may read.

## 0.14.9

- A mail rule's preview clears what the site cached while building it, as every other undo does.
- A site-wide setting the connector changes is read back as changed within the same request, whatever another
  process has cached meanwhile.

## 0.14.8

First public release. Caffyne Connect, for Frappe and ERPNext 15 and 16:

- Connects the site to Caffyne from its Caffyne page, by signing in to Caffyne or with a connection code.
- Signs each person in to Caffyne as the user they already are on the site, with a short-lived token the site gives
  them. No users, passwords or roles are created.
- Reads and changes records as that person, through the site's own permission checks, forms and workflows; each
  change once, all or none, and only with the person's approval or within the level they set in advance.
- Shows the site inside Caffyne, and Caffyne's chat inside the desk for users given the Caffyne User role.
- Runs routines as the person who set them up, with a grant a System Manager can revoke; routines only read until a
  System Manager lets them create records.
- Marks on each record's Activity what was done through Caffyne.
- Keeps a sealed record of every call Caffyne makes to the site, in the Caffyne Activity report.
