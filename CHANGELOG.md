# Changelog

Each release of Caffyne Connect, newest first. The version is the one shown on the site's Caffyne page.

On a bench that keeps one cache for several sites, clear each site's cached hooks (`app_hooks`) after installing any
release, before restarting its web workers (see Upgrading in the README).

## 0.14.26

- A request that stops on an unexpected error says whose code it stopped in: an app installed on the site (by its
  title), one of the site's Server Scripts (by its name), or Caffyne Connect itself. Before, only an app's internal
  name was given, and a Server Script or the connector's own code went unnamed.

## 0.14.25

- A record's PDF given or attached through Caffyne can be printed with the letter head the person chooses, as the
  print view's own letter head choice does. A letter head the site does not have, or has disabled, is refused by name
  with the ones it has.

## 0.14.24

- Uninstalling now removes everything the app added: its role and its assignment to users, its scheduled jobs and
  its four tables, as well as its page, module and the connection. Before, the role stayed while anyone held it, the
  scheduled jobs stayed until the next migrate, and the tables had to be dropped by hand.
- A call to one of the connector's entry points that does not say what to do is refused like any other unknown
  request, instead of failing with a server error.

## 0.14.23

- A record started from another one with some of its rows chosen, such as an order from a quotation with one of its
  options picked, now starts with those rows when it is first opened to be filled in, as the quotation's own dialog
  hands them. Before, the chosen option was only kept once the record was made.
- A method the connector's own tests add for themselves now runs only on a site set up for tests.

## 0.14.22

- A record with a very large table, such as a user's active sessions, a long bill of materials or a big invoice, can
  now be read: a read gives each table's first rows and how many it holds, and the rest are read a page at a time.
  Before, a record whose tables came to more than one answer holds could not be read at all.

## 0.14.21

- A DocType's definition, read through the API's `meta` read, can now include the pair of fields its calendar keeps a time in
  (`calendar`: its start and end fields, as the DocType's calendar declares them). A record made for a span of days, such
  as a shift for tomorrow, can then be checked to hold both its first and its last day.

## 0.14.20

- A record can now be made with the rows its own form fills from a button, such as a Payroll Entry's employees from Get
  Employees, before it is saved. Only what fills the record runs; anything that would save or send on its own is
  refused. The answer says which tables were filled.

## 0.14.19

- A set of changes that includes one the site saves on its own straight away (submitting a Payroll Entry, which makes
  its salary slips) now goes through in one go. The changes before it are saved first, that one is saved by itself,
  and the rest follow; the answer says which part was saved on its own. Before, the whole set was refused.

## 0.14.18

- Renaming many records at once is about a third faster: the site works out which kinds of record link to others once
  for the batch, instead of once a rename, and again only when something else in the batch changed.

## 0.14.17

- Caffyne reads the site and the person the way the desk boots them (the `boot` read): the site's versions, formats,
  currencies and skills, and the person's company, rights, Caffyne access and their apps' tools. Each chat turn reads
  it once, so the web, the phone and a phone whose site page is not signed in all see the site the same way. Nothing is
  written, even for a person who has never opened the desk.
- The API's version (the `kernel` method) is now 6.

## 0.14.16

- A DocType's definition, as Caffyne reads it, says whether its records decide who may do what (`governs_access`): the
  permission rules, a role, a person's roles, who may open a page or a report, role and module profiles, and User
  Permissions. Caffyne asks your yes on every change to them, whatever your approval mode.

## 0.14.15

- A routine's grant acts only as the person who published it, with their own rights. Its readers (people it names, or
  holders of a role it names) no longer act through it; a read made for one of them says `held_by`, and is made as the
  routine's person, kept to what both may read. A role others hold never widens what a routine reads.
- The API's version (the `kernel` method) is now 5.

## 0.14.14

- The API description (`openapi.json`) now gives the API's version, 4.

## 0.14.13

- A new read, `stamp` (API version 4): one mark of every DocType's definition as the person's desk loads it, which changes when a
  definition, its fields, properties or permissions change, with the apps, the site's User Permissions, or the person's
  roles, language and words. Caffyne keeps a DocType's definition under it, so a record opens in one request to the site.

## 0.14.12

- Asking a background job how it stands can wait, up to 8 seconds, until the job ends or its count of records made
  moves, so a job is followed without a pause between asks.

## 0.14.11

- A batch that makes a record and then refers to it in a later change to another record now goes in one call: the
  check that the other record has not changed since it was shown no longer reads that change's values before the
  record is made.

## 0.14.10

- A new read, `named_whole`: the records a message names whole by a name or title of two or more words, among the
  document types the site's global search lists that the person may read.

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
