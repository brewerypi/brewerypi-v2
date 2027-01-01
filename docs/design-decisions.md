# Design decisions

Decisions that shape the schema and services but are not (yet) visible in the
code. Built conventions live elsewhere: naming in `CONVENTIONS.md`, the
architecture summary in `CLAUDE.md`, per-release detail in `CHANGELOG.md`.

Each entry says whether it is **built** or **decided, not built**, so that
reading the code and reading this page cannot quietly disagree.

---

## Transfer frames and batch lineage

**Status: built.** Columns on `event_frames`, `event_frame_template_flows`
for what each end may be, `parent_flow` on
`event_frame_templates`, flow rules in `services/event_frames.py`, the graph
walk in `services/lineage.py`, and the `link_transfer` /
`trace_batch_lineage` tools on the operator tier.

Beer moves between vessels, and those movements are what tie one batch to the
next: several brews knock out into one fermentation, a fermentation is
centrifuged into a brite tank, part of a fermentation goes to one brite and
part to another. Today the model has no way to record any of that -- event
frames nest (a Mashing inside a Brew) but nothing connects a Brew to the
Fermentation it fed.

### The model

A transfer is **itself an event frame**, on the equipment that performs it,
with two new nullable self-referencing columns:

```
source_event_frame_id       -> event_frames.id
destination_event_frame_id  -> event_frames.id
```

A centrifugation from FV01 to BBT03 is an event frame on the centrifuge whose
source is FV01's fermentation frame and whose destination is BBT03's
conditioning frame.

Modelling a transfer as a frame rather than as a pointer between frames is the
key choice. A transfer has a duration, runs on real equipment, and carries its
own measurements (flow rate, turbidity, dissolved oxygen pickup) -- all of
which the existing event frame machinery already provides.

### Why these details

**Point at event frames, not elements.** `FV01` has held hundreds of
fermentations, so "from FV01" identifies nothing. Frame-to-frame gives real
lineage. People still choose in vessel terms: `list_event_frames` filters by
kind of equipment and kind of batch (`element_template_id` +
`event_frame_template_id` + `open_only`) and each row names its vessel, so
picking a source reads as "the fermenters -> fermentations -> FV01 B123"
rather than as an id lookup.

**Multiplicity lives in the number of transfer frames.** Two brews into one
fermentation is two wort cooling frames sharing a destination. One fermentation
split across two brite tanks is two transfer frames sharing a source. A
partial transfer is a frame that simply did not move everything. No join
table is needed, because the physical multiplicity *is* the number of
physical transfers.

**Destination is set late.** When a transfer starts, the receiving frame may
not exist yet. Both columns are nullable; expect the destination to be filled
in when the transfer closes or when the receiving frame opens.

**Volume is an attribute, not a column.** How much beer moved is essential for
yield and loss, but it is a measurement -- so it is an event frame attribute
on the transfer frame (numeric, BBL or hL), and flows into the historian like
any other reading. No schema work.

**Source/destination are NOT `parent_id`.** `parent_id` is *containment* (a
Mashing inside a Brew) and is governed by the A1 mirror rule. Source and
destination are *flow* between siblings. Two different relationships with two
different rule sets; conflating them would break A1.

**Available on any batch type, not a special "transfer" template.** A direct
FV -> BBT rack with no equipment in the path can just set `source` on the
conditioning frame, with no ceremonial transfer frame. A dedicated transfer
frame earns its place when real equipment is involved, or when splitting or
blending needs one row per stream.

### Rules

**A transfer is a step of a batch when it has only one possible partner at
that end; otherwise it is a batch of its own.** Wort cooling is the last step
of a brew and can only ever draw from that brew, so it is a child frame of the
Brew (on the wort cooler, inside the brewhouse) rather than a sibling
"knockout" batch. A yeast pitch is dosed into one wort stream, so it is a
child of the Wort cooling. A centrifugation runs on equipment that belongs to
neither the fermentation nor the brite tank, so it stays a top-level frame
with both ends chosen.

This reverses the earlier rule that knockout always gets its own top-level
transfer frame, created as the brew closes. That shape could not survive the
containment rule below (a transfer created at the brew's close no longer fits
inside the brew), and it asked operators to re-enter, on every brew, a source
that the equipment layout already fixes. Nesting gets both for free: a child
must sit inside its parent's window, so "the brew stays open until the wort
has left" is structural rather than a convention to remember.

**The implied end is declared once, on the template, and stored on every
frame.** `event_frame_templates.parent_flow` says which end of the transfer
the parent batch is: `source` (Wort cooling draws from its Brew) or
`destination` (Yeast pitch delivers into its Wort cooling). The service fills
that end in when the frame is created -- before the other end is known, which
matters because a wort cooling routinely starts before anyone has picked the
fermenter -- and refuses to clear it or point it elsewhere. Only the other end
is ever chosen: which fermentation the wort goes to, which fermentation the
yeast comes from. (A yeast propagation is an ordinary fermentation batch, so
"wort only, into a propagation" is just a second Wort cooling in the same brew
with a different destination, and needs no special case.)

Two alternatives were rejected. *Inferring* the parent at trace time would
keep the link out of the table, but it would make lineage walk containment as
well as flow, and those are kept apart for good reason (see below). *Asking
for it* on every frame keeps the walk pure but makes a forgotten source a
silent hole in the lineage. Declaring it on the template and writing it to the
frame keeps the lineage walk a plain walk over recorded links with nothing to
forget. The cost is that a frame can now be both nested in and linked to the
same parent, which the close path has to know about:

**Closing a batch closes the transfers inside it.** A separate transfer still
running out of a brew blocks the brew's close. A step of the brew cannot, or
no brew with a wort cooling could be closed in one action -- so a transfer
that is among the descendants being closed in the same call is judged at the
instant it will end, where it still fits. Nesting wins over flow in exactly
this one place.

Changing a template's `parent_flow` never rewrites frames that already exist.
They keep the links they were given and pick the rule up the next time
`link_transfer` touches them.

**Each end may only be a batch type its template allows.** Any two batches
at a site used to be linkable if their times fit, so a Brew could have a
Color analysis as its source. `event_frame_template_flows` now lists, per
template and end, the batch types that end may be. A Wort cooling allows
Brew as its source and Fermentation as its destination; Brew and
Fermentation list nothing.

- *An empty end can't be linked*, and the web doesn't show it. The
  alternative, empty meaning "anything", would keep offering a source and
  destination on every Brew until someone configured it not to.
- *The rule is about the batch holding the link.* A Fermentation lists
  nothing and is still where wort coolings go. Racking straight from a
  fermenter to a brite tank puts the source on the Conditioning, so that is
  the type that allows Fermentation.
- *An end `parent_flow` fills in has no list*, because it isn't a choice.
  Setting `parent_flow` empties it. Clearing `parent_flow` doesn't bring a
  list back: say what the end may be.
- *The two ends are separate lists, not pairs.* A centrifuge that also sends
  beer back lists Fermentation and Conditioning at both ends, which also
  permits a fermentation-to-fermentation run. Pairs would forbid it, at the
  cost of a destination list that changes with the source.
- *Only a link being made is checked.* One recorded before the lists changed
  stays, survives edits to its times, and is still shown so it can be
  cleared, because it blocks deleting the batch it points at.
- *Deleting a batch type drops the rules naming it.* They are configuration,
  not history, and a type with batches can't be deleted anyway.
- The migration allowed every pair already linked. Types a site had set up
  but never linked had to be added by hand.

**An end can be required, checked when it has to be known.**
`is_source_required` stops a batch starting without its source: beer comes
out of something that already exists. `is_destination_required` stops one
finishing without its destination, not starting, because the destination is
set late (above). Both are off by default.

- *It blocks rather than warns* (the user's decision), as a required
  property does: a warning people can press past leaves holes in the
  lineage. The cost is that one missing record holds up the next batch on
  exclusive equipment, so turn it on only where staff record the batches it
  needs and keep a source open until the beer has left it.
- *A required end needs a list*, and never applies to an end `parent_flow`
  fills in. If deleting a batch type empties the list, the end stops being
  required (`required_flow_ends`), or no batch could start again.
- *Required means it can be changed, not cleared*: a source always, a
  destination once the batch has finished.
- *Finished batches are left alone.* One running when the rule arrives needs
  its destination to finish, but isn't asked for a source.
- *Closing can name the destination* (`close_event_frame`'s
  `destination_event_frame_id`). Linking first and closing second fails when
  the receiving batch has closed since, because a running batch can't link
  to a closed one; a required destination would then have no way out.
- *A step lacking its destination stops its parent closing*, named in the
  refusal, before anything is closed.

**Timing is contained at both ends.** A transfer's window must sit *within*
each endpoint's window: beer cannot leave a batch that had not started or had
already finished. An open endpoint runs to +infinity, so it constrains only
the start; an open transfer runs to +infinity too, so it needs an open
endpoint at each linked end. One rule then covers what look like two: closing
a batch while a transfer is still running out of (or into) it is refused
because the open transfer no longer fits.

This makes frame boundaries a **configuration convention** rather than a free
choice, which is the real cost of the rule. A knockout only links if the brew
stays open until the knockout finishes and the receiving fermentation is
already open when it starts. Both match how the vessels are actually used --
the fermentation is claimed before wort arrives, and the brew day is not over
while wort is still moving -- but a brewery that closes its brew when the
kettle empties will hit a refusal and have to move that boundary.

Containment is re-checked whenever an endpoint's window moves or closes, so
the database never holds a link that the create path would have rejected.
Deleting is refused the same way: a batch cannot be deleted while a transfer
points at it, and the guard covers the whole subtree a delete would cascade
through, since deleting a Brew takes its Mashing with it. Deleting the
*element* is refused too, for the same reason. Unlink first, deliberately --
lineage is the one thing a delete must not quietly destroy.

**The flow graph genuinely cycles, and that is legitimate.** Beer can go
FV -> BBT for conditioning and later come back BBT -> FV. The returning beer
is *the same batch*, so the return transfer points at the **original**
fermentation frame -- not a new one. Creating a second fermentation frame
would invent a batch that never existed, double-count volume, and break
traceability.

Three consequences follow:

1. **Visited-set traversal is mandatory, not defensive.** Any lineage walk
   must track visited frames or it will loop forever on a re-blend. Same
   pattern as `_subtree` and `build_tag_name` in the services, but here it is
   load-bearing rather than belt-and-braces.
2. **A batch expecting beer back stays open**, and that is what keeps the
   lineage honest: while the fermentation frame is open, the exclusive-element
   overlap guard holds FV01 against any new fermentation, so there is no way
   to accidentally invent a second batch for the returning beer. Containment
   then accepts the return with no special case -- the fermentation started
   long before, and its open end imposes no upper bound. If the frame *was*
   closed, `reopen_event_frame` is the correction path (and re-runs the
   overlap guard, so a vessel that has since been refilled correctly refuses);
   the transfer tools never quietly resurrect a frame.
3. **Volume accounting must net inbound against outbound.** Summing inbound
   transfers to derive batch size would over-count returned volume. Any yield
   or loss metric has to treat transfers as directional, or it will produce
   plausible-but-wrong numbers.

**Containment stays strictly acyclic** (A1-enforced), while **flow is
permissive and cycle-tolerant**. Keeping the two rule sets apart is what makes
this safe.

### What it unlocks

The traceability query a brewery cannot get out of a spreadsheet: *"which
brews are in this canning run?"* walks the graph backward through packaging ->
conditioning -> centrifugation -> fermentation -> wort cooling -> brews.

`trace_lineage` returns that walk flat -- every frame reached with the depth
at which it was first seen, plus the edges between them -- because a graph
that re-blends and cycles has no faithful tree form. Each edge names the frame
that *carries* the link, which is the transfer itself, so a dedicated
centrifugation frame and a direct rack (the receiving frame simply naming its
source) read through the same structure.

**The walk runs to the end of the trail, and is bounded by size, not depth.**
A trace that stops partway is no use for traceability, so `max_depth` is
optional and unset by default (it was 10, capped at 50). What makes a trail
large is yeast. Every yeast pitch links a fermentation to the one its yeast
was cropped from, so a walk that follows yeast reaches back through every
generation to the last time fresh yeast came in, and forward from an old brew
to nearly everything brewed since. That is a true answer and sometimes the
wanted one, but it is not the answer to "whose wort is in this can". So:

- `exclude_event_frame_template_ids` leaves a kind of transfer out of the
  walk. Passing the Yeast pitch template asks the wort question; passing
  nothing asks for everything connected. It is a list of templates rather
  than a "yeast" flag because the schema has no notion of yeast -- that is
  the brewery's name for one of its batch types -- and the same lever serves
  any other stream a brewery wants to set aside (a blend-back, a CIP return).
- `max_frames` (default 500, ceiling 5000) stops a walk that is simply too
  big to return.
- `truncated` is true when a *limit* left part of the trail unwalked, and
  false when frames were left out by an exclusion, which is a choice, not a
  loss. A clipped graph is never mistaken for a complete one.

One thing the containment rule now asks of yeast: the fermentation a pitch
draws from must still be open when the pitch happens. A brewery that closes a
fermentation when the beer leaves and crops the cone afterwards will be
refused, and has to hold the batch open until its yeast is used. Left as is
deliberately; revisit if it proves to fight real practice.

---

## Vocabulary layer

**Status: decided, partly built.**

Users are brewery staff, not database users. The agent speaks their language;
the schema keeps its own names.

- `Enterprise` = company. `Site` = the location name ("Atlanta", "Brew 1").
  `Area` = a physical zone (brewhouse, cellar, packaging) or a virtual one
  (Utilities). `Element` = equipment carrying more than one measurement.
  `Tag` = a measurement or data point. `MeasurementUnit` = unit of measurement.
- `Lookup` is called a **"list"** in conversation ("the FV Status list"), and
  its values are "options". The table keeps the name `Lookup`; only the
  vocabulary translates. Renaming the table would be churn for no gain.
- The three data shapes, which is the distinction that actually matters:
  a **tag alone** is continuous data; an **element with element attributes**
  is grouped continuous data; an **event frame with event frame attributes**
  is batch data.
- Batch names vary by equipment: a brewhouse batch is a **brew**, an FV batch
  a **fermentation**, a centrifuge batch a **centrifugation**, a BBT batch
  **bright beer** or **conditioning**, a packaging batch a **canning run**,
  **bottling run** or **kegging run**.
- Never *lead* with "element", "event frame", "tag" or "attribute", but mirror
  those terms back when the user uses them first. Some users know PI and will
  be annoyed by translation.
- Units follow the brewery: gravity in Plato or specific gravity, temperature
  in F or C. Echo whatever the tag carries; do not normalise.

---

## Timezones and the OAuth seam

**Status: built.**

Readings are stored UTC and converted at the MCP tool boundary; the model
never does timezone arithmetic. `resolve_timezone(session, site)` in
`brewerypi/timezones.py` is the single seam: the signed-in user's own zone
(`users.timezone`) when they have set one, else the site's, else UTC. The
user's zone drives **both** entry and display, so a remote brewmaster reads
and types times in their own clock.

Every tool routes through that function, so the identity cutover was a
one-function change rather than a refactor. A user with no zone set sees
site-local time, which is right for on-site staff -- leave it blank for them.

---

## Identity and access

**Status: built (identity, scoping and attribution).**

### Who signs in, and how

Staff sign in through **WorkOS AuthKit**, which offers Google, Microsoft and
an email magic link on one page -- breweries split between Gmail, Microsoft
365 and plain email addresses, and no single social login covers all three.
AuthKit runs the OAuth flow, including the dynamic client registration that
Claude's custom connectors use; the MCP server is only a resource server
that verifies AuthKit's JWTs (FastMCP's `AuthKitProvider`).

A person is **their verified email**. The token carries only WorkOS's user
id (`sub`), so the first time a subject is seen the server asks the WorkOS
API for that user's email, requires it to be verified, matches it to a row
in `users`, and stores the subject in `users.auth_subject`. Later calls
match on the subject alone. The column is provider-neutral on purpose:
switching identity providers means clearing the subjects, and everyone
re-links by email on their next sign-in.

### Signing in to the web app

The web app is a confidential client of the same AuthKit, so a person is the
same person on every consumer, matched the same way by verified email. The
differences follow from it being a browser application rather than a resource
server. It runs the authorization code flow itself, and WorkOS hands back the
email directly, so there's no separate lookup.

**The cookie holds who, never what.** The signed session cookie carries only
the WorkOS subject and session id. Each request resolves the subject against
`users` again, as the MCP tiers do on each tool call, so deactivating someone
or removing their access applies on their next click rather than at the next
sign-in. That is one query per request, which is a good price for access that
can't go stale.

**Signing out ends the AuthKit session too.** Clearing only our cookie would
leave AuthKit signed in, and on a tablet shared across a shift the next person
to press Sign in would become the previous person without being asked. Pages
are `no-store` and also reload themselves when the browser restores them on
Back, because a restore from memory never reaches the server.

**No way to run it with sign-in off.** `MCP_AUTH=none` exists for local work on
the tools, and it means "unrestricted". A browser app on a shared network is a
worse place for that switch, so the web app doesn't have one. Local work signs
in through the WorkOS Staging environment.

### Changing batches from the web

Every web write but a delete is **one form and one press**. Staff asked for
fewer clicks more than once, and a review page doubled every write. A delete
still goes to a confirm page, because it leaves no trace.

**Pressing runs the real write.** A refusal comes back on the same form, in
the service's own words, with what was typed kept, and the web layer holds no
copy of the batch rules to drift from them. The services leave the
transaction to their callers, so a refused or warned write rolls back whole.

**Only a warning stops a save** (a time in the future, a reading outside its
batch). The form comes back with the warning and a "... anyway" button.
Pressing it accepts those exact warnings, which the form sends back: a value
retyped into a different warning stops once more, so nothing is saved
against a warning nobody saw. Whatever a review page used to tell people is
on the form itself, such as the steps and end values a close records.

**Every form carries a pass spent on use**, kept in the session. One
mechanism covers two risks: a double tap can't start two batches, and
another site can't submit the form. A sign-in keeps its last twenty passes,
so several open tabs each work. A spent or aged-out pass brings the form
back with what was typed and "Nothing was saved", never a lost entry. A
small script also drops a second tap before it is sent, which would
otherwise replace the saved result with that message.

**Several measurements in one press.** A running batch's page, and a piece
of equipment's page, show a box per measurement under one shared time.
Blank boxes are skipped. It is all or nothing: one bad value saves none,
and the page comes back with the message beside that box and every value
kept, so nobody has to work out which half of a round went in. Boxes start
empty rather than holding the latest value, which would make recording
yesterday's gravity again one careless press away; the latest is shown
beside each box instead. A finished batch has no boxes: its readings are
corrected one at a time, from See all.

**A batch runs its steps from its own page.** Starting a Mashing used to
mean going to the mash mixer, starting it there, and choosing the brew it
belonged to. But the brew's type already names its steps and what kind of
equipment each runs on, so its page lists them in step order and starting
one is a single press: the equipment is the one of that kind inside the
brewhouse (a short choice of buttons when there are several, with busy
ones saying what they are busy with), the parent is the brew, and the
name is the brew's. One time box above the steps, defaulting to now,
serves every button, for when staff catch up after the fact. Finishing a
step is a press too.

- **Nothing finishes another step.** Starting Lautering leaves Mashing
  running: steps often overlap, and the user decided against finishing
  the running one automatically.
- **A finished step offers "Start another".** Steps do repeat, such as a
  double mash or a second wort cooling into a propagation tank. Step order
  is only a hint: the first step that hasn't run and has free equipment
  gets the main button, and nothing is enforced.
- **Some cases still need a page.** A step whose type requires a source, or
  has a required property with no default, opens the start form with the
  rest filled in. Finishing a step that has running steps of its own, or
  still needs a destination, opens the close page, which lists what closes
  with it and asks where the beer went.
- **"... anyway" repeats only the press that was warned.** The accepted key
  names the button as well as the warnings.
- **Enter never presses a step's button.** Enter presses a form's first
  button, so a hidden one comes first: it records the boxes when there
  are some, and is disabled when there are none.

**One form, measurements under each step.** The page is one form with one
time: the batch's own measurements first, then its steps, each run with
its measurements under it -- boxes while it runs (deeper running steps
too, headed "Rest on P1"), a summary with See all once it has finished.
Record readings saves the boxes. **Start and Finish save them too**, at
the same time and all or nothing (the user's decision), so a mash-out
temperature and Finish Mashing are one press; a bad value or a refused
step saves neither. HTML can't nest forms, which is what forced one form,
and one time for the page is simpler anyway. Each reading is checked
against its own step's window, and a warning names the step.

**Properties are changed on the batch's page.** They sit above the
measurements, a box each holding the current value, on a finished batch too:
a wrong brand is often noticed late. They are in the same form, so every
button saves them with whatever else was typed, all or nothing. Since a
Record readings press sends the brand box back untouched, each box also
sends the value it was shown with, and only one that differs is written.
Otherwise a page left open on a tablet would undo a brand corrected
elsewhere. A property has no time, so saving one alone ignores the time box.

A step's breadcrumb runs through the batch it is part of (Springfield >
BH1 > Brew 88), however it was reached, and its equipment is linked beside
its type instead. The equipment page keeps its Start buttons, so a step
can still be started from there.

**Measurement views narrow a batch's list.** A view is a batch type's named
choice of its own measurements ("Daily checks"). The user's decisions:

- **Shared, with a shared default.** Everyone at the site sees the same
  views, and at most one per batch type is the default (a partial unique
  index enforces it). Personal views and personal defaults were considered
  and turned down.
- **"All" always exists and is never stored.** It is what a page shows
  without a view, so it can't be deleted or miss a new measurement. No view
  can take its name.
- **Only administrators make them**, in the web app as well as over MCP.
  These are the web app's only configuration pages; they check `CONFIGURE`
  (`forms.configurable`), where every other page needs reading or operating.
- **Own measurements only.** A brew's measurements sit on its steps, so a
  brew has nothing to put in a view: its page always shows its steps whole.
  Properties always show too.

The chosen view is in the page's address (`?view=`) and in its form, so a
save comes back to it; an unknown one, such as a view deleted since, falls
back to the default. On a running batch the view buttons post the form, so
switching keeps what was typed, and a box with something in it stays visible
whatever the view: nothing is saved or refused out of sight.

**The site page groups by area.** Running batches and equipment are both
grouped by where they are, which is how people walk the building; batch type
is still a filter. An element's only link to an area is where its readings
are stored (`tag_area_id`), which may be unset, so it falls back to its
parent's area, then to the one area everything inside it shares (a brewhouse
that only holds other equipment). Anything else is listed under "No area
set". A step stays inside its batch, whatever area it runs in.

**Plain forms, no HTMX.** HTMX was the plan, but a form followed by a full page
does this job with no JavaScript dependency to keep current. It remains an easy
addition if a screen ever needs to update in place.

### Provisioning: an allowlist

AuthKit will authenticate anyone, so authentication grants nothing. A
signed-in person with no `users` row, an inactive one, or no membership is
refused on every tool call, with a message saying to ask an administrator.
The first account is created on the server with the `brewerypi-users` CLI
(the bootstrap: admin tools need an admin to exist); after that the CLI or,
from phase 2, admin tools add people.

`is_active = False` is how someone leaves. Deleting a user is refused once
any reading or batch names them -- a departed brewer's batches still need an
author. Someone who never recorded anything, such as a mistyped email, can
still be deleted.

### Roles: per enterprise, optionally narrowed to sites

```
users        1--* memberships *--1 enterprises      role: operator | admin
memberships  1--* membership_sites *--1 sites       when has_all_sites = 0
```

A membership gives one user one role in one enterprise; a user may belong
to several enterprises with a different role in each. `has_all_sites`
(default true) means every site, including ones created later -- nobody has
to be re-granted when a brewery opens a taproom. When false, the user sees
only the sites listed in `membership_sites`.

The explicit flag, rather than "no rows means all sites", is deliberate:
deleting a site cascades its grants, and under the implicit rule a user
restricted to just that site would silently be promoted to all of them.
With the flag, an emptied restriction means no sites, which fails closed.

Sites are a clean boundary because everything below one -- areas,
equipment, readings, batches -- belongs to exactly one site, and transfers
are already required to be same-site, so lineage never crosses it.
Measurement units and lists are enterprise-wide: site-restricted members can
read them, but changing them, creating sites, or changing the enterprise
needs an **unrestricted admin**.

`users.is_superuser` sits above enterprises. It exists because creating an
enterprise cannot require being an admin *of* it; superusers also manage
users server-wide.

### Tiers stay two processes

The operator and admin connectors remain separate processes. The tier
decides **which tools are offered** (operators should not carry ~80 tools
in context); the user's memberships decide **what they may do**. Everyone
signs in as themselves on either connector. The admin process refuses
anyone who is neither a superuser nor an admin somewhere.

Each tier is its own OAuth protected resource, and discovery lives under
`/.well-known/` at the host root, so in deployment each tier gets its own
hostname rather than a path prefix -- `operator.mcp` and `admin.mcp`, each
named for its tier. A connector's display name in Claude is the user's own
label and says nothing about where it points, so the URL has to: a bare
`mcp` for the operator tier invited adding the admin URL under an
"operator" name, which happened in the first test.

### Phases

1. **Identity (built).** `users` / `memberships` / `membership_sites`, the
   `brewerypi-users` CLI, AuthKit sign-in on both tiers, the allowlist and
   admin-tier gate, and the user's timezone in `resolve_timezone`.
2. **Scoping (built).** Every list/get filters to the caller's enterprises
   and sites; every write checks the caller's role where the row lives;
   user and membership admin tools. See *How scoping is enforced* below.
3. **Attribution (built).** Who recorded a reading, who started or closed a
   batch, and who last changed either. See *How attribution is recorded*
   below.

### How scoping is enforced

Every row lives at a **place** -- an enterprise, and for everything below
a site, one site. `brewerypi.access.locate` finds it by walking foreign keys
upward, and one function, `allowed`, compares the place with the caller's
grants. Keeping the decision in one module, rather than in each tool,
means one table of rules to read and one to test.

| Level | Needs | Used for |
|---|---|---|
| read | any membership; the site, if the row has one | lists, gets |
| operate | read (every role) | readings, batches, transfers |
| configure | admin at the row's site; an admin of **all** sites when the row has none | setup below the company; the company, its lists and units |
| configure enterprise | admin of all sites | creating or deleting a site, managing people |
| superuser | `is_superuser` | creating or deleting a company, server-wide user fields |

A row outside the caller's companies or sites is reported as **not found**,
in the same words as a missing id, so another company's ids reveal nothing.
A row they can see but not change is refused with a reason. Site-restricted
admins configure their own site, but deleting it is company-level: it
changes what everyone else in the company can see.

Each MCP tool declares the rows it names, with the level it needs on each
(`@_guard(tag_id=(Tag, OPERATE))`), and lists filter their results. A test
fails any tool that declares nothing, so a new tool cannot ship unscoped by
omission. Checking only the named rows is enough because the services
already require referenced rows to be in the same site or company -- a
transfer's ends, a tag's list, an element's tag area -- so a call cannot
reach across the boundary through a row it did not name.

**People.** Managing who belongs to a company takes an admin of every site:
a site-restricted admin able to grant memberships could grant themselves
the rest. Admins see only the people in companies they administer, and
add someone in two steps -- `create_user` (the sign-in list, which grants
nothing) then `create_membership` by email. Fields that apply across every
company -- deactivation, superuser, resetting a sign-in -- need a
superuser; anyone may change their own name and timezone. Memberships are
snapshotted at the start of each call, so a change applies on the person's
next request without reconnecting.

When `MCP_AUTH=none` the server runs with no sign-in at all -- every tool
open, as before identity existed. It is for local development and tests
only, and it must be set explicitly: a server with neither AuthKit
configured nor `MCP_AUTH=none` refuses to start, so a forgotten environment
variable fails closed instead of publishing an open database.

### How attribution is recorded

Authorship lives in columns on the rows themselves, not in a separate log:

| Table | Columns |
|---|---|
| `tag_values` | `recorded_by_id`, `updated_by_id` |
| `event_frames` | `started_by_id`, `ended_by_id`, `updated_by_id` |

All are nullable foreign keys to `users`. **NULL means not known**, never
"nobody": rows from before attribution stay NULL rather than being credited
to someone by guesswork, and a server run with `MCP_AUTH=none` has nobody to
name.

**A change keeps the author.** Correcting a reading or moving a batch's times
leaves `recorded_by_id` / `started_by_id` alone and sets `updated_by_id`.
Otherwise someone would be shown as having recorded a value they never
entered, or the corrector would erase who took the original reading. A call
that changes nothing records nothing. Reopening a batch clears `ended_by_id`:
it is no longer ended, so nobody ended it. Linking a transfer counts as a
change, even when it is the routine late link.

**Automatic work belongs to whoever triggered it.** Default values a batch
writes at its boundaries are recorded by the person who opened or closed it,
and closing a batch closes its open nested batches in that person's name.

**The services take a user id** (`started_by_id=...`) instead of reading
`current_user()`. They stay usable by any consumer and free of request state,
and importing `identity` from a service would be circular anyway. The cost
is that a tool can forget to pass it, so the tests sign in and check each
write.

**What this does not answer.** Only the latest change is kept, with no time
and no previous value, and a deleted reading or batch leaves no trace. If a
brewery needs a full history -- who changed what, from what, and when --
that is an append-only log alongside these columns, not a replacement for
them; it has not been built. Readings don't record when they were entered,
only `observed_at`.

Tools show authors as the person's name, or their email if they have none.
That means operators see the names and addresses of colleagues who share
their rows, which is the point of attribution and no wider than the rows
themselves; the people tools remain admin-only.

---

## Batch measurements and their window

**Status: built** -- the window, batch properties, the back-to-back refusal,
and the rule that batches on non-exclusive equipment hold no measurements.

A batch's measurements are event frame attributes, and their wiring is
ELEMENT-scoped, as upstream's is: one tag per element and attribute template,
shared by every batch of that type run on that element. A reading carries no
batch id. What makes a reading "this batch's" is only its time: the batch page
counts readings from `started_at` to `ended_at`, **both ends inclusive**, so
the end value written at close is part of the batch it closes. That choice has
two edges: batches running side by side, and batches back to back.

### Batches running side by side

On a non-exclusive element such as a brewhouse, two brews overlap and share
the same Gravity tag, so each brew's window takes in the other's readings. An
exclusive element can't overlap itself, so a fermenter is unaffected.

**Rule: a batch on non-exclusive equipment holds properties, not
measurements.** A Brew's measurements live on its steps, because each step
runs on an exclusive child element (one mash in the mash mixer, one boil in
the kettle) whose batches cannot collide. Original Gravity, which feels
brew-wide, is taken at knockout or wort cooling. What really is brew-wide is
what the brew *is*, its brand, and that is a property (see *Batch
properties* below), which no two batches share.

**A refusal, not a warning.** This was first planned as a warning, "in case
a brewery has a reason". But marking equipment non-exclusive says one thing:
batches on it may overlap. That is the only reason to do it, and overlap is
exactly when batch measurements break. A brewhouse that never runs two brews
at once can be marked exclusive and keep its measurements; one that does
gets mixed-up readings. No case is left where a measurement on
non-exclusive equipment is right. Two guards, both in the services:

- `create_event_frame_attribute_template` refuses a measurement
  (`is_property` false) on a batch type whose element template is not
  exclusive, pointing at a step or a property.
- `update_element_template` refuses turning `exclusive` off while a batch
  type on that template has a measurement, naming each one.

`event_frame_templates.element_template_id` and `is_property` are both fixed
at creation, so there is no third way in. Equipment measurements (element
attributes) are unaffected: a brewhouse's steam pressure is continuous data
on the equipment, not batch data. A database from before the rule may still
hold such a measurement; nothing removes it, and the pages still show it.

The lab instruments in the first pilot show the pattern: an Alcolyzer or
XTF analysis runs on non-exclusive equipment, and its ABV, AE, OE and RDF
are instrument results entered as properties, one value per analysis. The
cost of the rule shows there too: a Micro analysis Status can only be a
property, so as it moves from pending to complete only the latest value is
kept. If that history matters, the answer is a step on exclusive equipment,
or the batch id held in reserve below.

**Held in reserve:** an optional batch id on `tag_values`, so a batch shows
only readings recorded for it. It is the only option that fully removes the
overlap, but it is a schema change, a departure from upstream, and every
write path (MCP included) would have to say which batch a reading is for.
Worth it only if a brewery needs brew-level *measurements* on overlapping
brews; brand needed a property, not this. A tag per batch was considered and
rejected, as upstream rejected it: tags would multiply with every batch.

### Batch properties

**Status: built.** `is_property` / `is_required` on
`event_frame_attribute_templates`, the `event_frame_properties` table, the
rules in `services/event_frame_properties.py`.

A **property** is what a batch is, as opposed to what was measured during
it. Brand is the one that matters: it is fixed for the batch, picked when the
batch starts, and it is how batches get grouped more than anything else. A
reading belongs to a batch only through its time, and two brews in flight on
one brewhouse share the time, so the earlier brew's window took in the later
brew's brand. A property is kept against the batch itself, one row per batch
and property, so overlapping batches cannot mix theirs up, and "every Lager
batch" is a plain query across brews, fermentations and canning runs. It is
the same idea as an AF event frame attribute with no data reference.

- **The batch type decides.** A property is an attribute template with
  `is_property` set, so a batch type has a brand when it defines one, the
  way it has a gravity. A cleaning defines none; there is no "has a brand"
  switch on the template, and no "None" option on the list, which would
  count as a brand and could be picked for a fermentation.
- **Required where defined.** `is_required` stops a batch of that type
  starting without a value, so a missing brand only ever means the type has
  none. It is checked at the start, so batches older than the setting show
  "not set" rather than refusing anything. Only a property can be required.
- **Fixed kind.** `is_property` is set when the attribute is created and
  never changes, so nothing converts readings into properties. To switch,
  delete and recreate. A property has no tag and no wiring, takes a start
  default at most (a database check refuses an end default), and the start
  default becomes the batch's value rather than a reading.
- **A brand changes where the beer does.** A Lager brew feeds a Dry Hopped
  Lager fermentation; an IPA fermentation feeds a Hazy IPA conditioning.
  Each batch's brand is picked when it starts, so nothing is copied down the
  line and nothing needs keeping in step. Left blank, a property takes its
  start default, then the value its source batch (`source_event_frame_id`)
  holds on the same list, which covers a packaging run drawing from a brite
  tank.
- **The one warning.** A batch whose brand differs from its source is
  normal, so that is never flagged. What is flagged, once, is the batches
  going *into* one batch disagreeing: a Lager brew and an IPA brew knocking
  out into the same fermenter. The check looks one hop upstream (the batch's
  source, and each transfer into it or that transfer's source), which keeps
  yeast out: a yeast pitch delivers into a wort cooling, not into the
  fermentation, so its donor is never compared. Catching one IPA brew going
  into a Dry Hopped Lager fermenter would need the list to know which brands
  are made from which; not built.
- **What is kept.** The value and who set it and last changed it, like a
  reading's attribution, with no time and no history. Deleting a batch takes
  its properties; deleting a property deletes its values behind a preview
  that counts them; a list option a batch holds cannot be deleted, and
  `delete_user` counts property authorship.

### Back-to-back batches

**Status: built** (`_check_overlap` in `services/event_frames.py`).

**On exclusive equipment, a batch may not start at the moment the previous
one ended.** Its start must come at least a second after: 09:00:00, then
09:00:01. Equipment that is not exclusive may overlap anyway, so it is
unaffected.

The reason is physical. A vessel empties before it fills again, so two
batches touching on a fermenter is always an entry mistake. In-line
equipment such as a wort cooler can switch destinations at once when a valve
swings, but times are kept to the second, so the second cooling starts at
least a second later. The web's time boxes show and take the second, and
pages always show seconds, so two times in one minute can be told apart and
a refusal can be fixed by the second. A box left on its
prefilled "now" saves the exact moment, so batches pressed as they happen
are rarely refused.

Allowing it would have broken the batch window. A reading at the shared
moment falls in both windows. With boundary defaults it is worse than a
duplicate: the closing batch's end value (say, FV Status "Empty") and the
next batch's start value ("Ready to fill") would be written at the same
instant on the same tag, and the later-written start value would become the
finished batch's latest. No counting rule gets both cases right, since
excluding the end instant would drop the end value written at close.
Refusing the touch keeps both ends of the window inclusive and unambiguous.

Two alternatives were rejected. A *warning* would let the contradiction in
whenever someone pressed "... anyway", and nothing at that moment is correct
to accept. *Moving the time* automatically would change a time the operator
entered.

An earlier version of this note claimed that refusing touching batches would
break transfers. It would not. A transfer is checked for *containment*
against its endpoints, which are on other equipment, and touching is only
refused between batches on the *same* equipment.

Batches that already touch are left as they are. A reopen or a time edit on
one of them is refused until the times are separated.

---

## Delete philosophy

**Status: built.**

Two principles govern every delete guard, and they explain why the rules are
not uniform:

**Explicit intent versus incidental cleanup.** `delete_tag` is explicit -- the
user named that tag -- so it is allowed, cascades its readings, and protects
via an informed-consent preview (count and date range) rather than refusal.
Unwiring is incidental -- the user asked to remove a *link* -- so it never
refuses over data it was not asked to touch; it removes an owned tag only when
disposable and otherwise leaves it standing.

**Durable structure refuses; episodes cascade.** `element_templates`,
`event_frame_templates` and `elements` all refuse to delete while they have
children, because a child has independent meaning and losing a subtree is
expensive. `event_frames` cascade to their nested frames, because a Mashing
has no life apart from its Brew. Same reasoning will apply to any future
self-referential table.

**Flow links refuse, containment cascades** -- the same distinction inside one
table. A frame's `parent_id` children go with it, while a frame that a
transfer points at cannot be deleted at all, because that link records
something that physically happened between two batches and no other row
carries it. The guard tests the whole subtree the cascade would reach, so
deleting a Brew is refused when the transfer points at its Mashing.

Readings are the one thing nothing destroys by accident: `tag_values.tag_id`
is NOT NULL, so readings cannot outlive their tag, and `delete_tag` behind a
confirm preview is the only bulk path that removes them.

---

## Calculated measurements

**Status: built.** Storage, the formula parser (`formulas.py`), the save
checks and refusals of hand entry (`services/calculations.py`), the engine
(`services/recalculation.py`), the admin tools and the web's *calculated*
marker. What is deliberately not built yet is under *The formula
language*.

A brewery defines a calculation once, and Brewery Pi records its result
whenever an input changes: as ordinary readings (a calculated measurement)
or as a batch's property value (a calculated property; see *Two kinds of
result*). Defining metrics once keeps the agent from improvising arithmetic,
which is the main lever on the quality of its answers. Because a calculated
measurement is a reading on a tag, everything that already reads tags shows
it unchanged: the batch page, `get_tag_values`, `tag_value_stats`, and later
Timescale. It is the same idea as an AF analysis writing to a PI point.

### The first case: apparent degree of fermentation

On the Fermentation batch type:

- **OE** (original extract, °P) is a **property**, entered by hand. It is one
  value for the batch with no time, which is what a property is. It is not
  required: a fermenter filled from several brews has no known OE at start,
  and `update_event_frame_property` sets it once the brewer has the number.
- **Gravity** (apparent extract, °P) is a measurement, entered by hand, as
  is volume on the wort cooling.
- **ADF** (%) is a calculated measurement:
  `(OE - Gravity) / OE * 100`.

With extract in Plato there is no `- 1` in the denominator: 0 °P is water.
`(OG - SG) / (OG - 1)` is the specific gravity form. OE 12 °P and AE 2.4 °P
give 80.0 %; the `- 1` would give 87.3 %.

**Why OE is not calculated.** A volume-weighted gravity over the wort
coolings into a fermentation was considered and set aside. Calculating OE
means modelling every inflow correctly -- yeast propagations and slurry,
water top-ups, blends, dry hops -- and each one missed is a confidently wrong
OE. The brewer's measured OE is the number they trust anyway.
`weighted_average` across transfers stays available as a later function if a
case needs it.

### Two kinds of result

The inputs decide what a calculation produces:

| Inputs | Result | Stored in | Equipment |
|---|---|---|---|
| All properties | Calculated **property**: one value per batch, no time | `event_frame_properties` | Any |
| At least one measurement | Calculated **measurement**: a series, one point per reading | `tag_values` | Exclusive only |

The admin sets `is_property` as for any attribute, and saving checks it
against the inputs: a calculated property uses only properties (a
measurement input would mean picking one reading out of a window, which
brings the overlap problem back), and a calculated measurement needs at
least one measurement, since that is where its timestamps come from (for
now exactly one: with two series it is not yet decided which readings
pair up). ADF is
a calculated measurement: OE is a property, Gravity a series. ABV from OE
and a hand-entered FG property, or % of a target OE, are calculated
properties.

**A calculated measurement only on exclusive equipment.** Recalculation
replaces a batch's series inside its window. On non-exclusive equipment two
batches overlap and share the tag, so replacing one batch's series deletes
the other's values in the overlap, and what is stored depends on which batch
was recalculated last. Example: Brews 101 (Lager, target 12 °P, 06:00-14:00)
and 102 (IPA, target 16 °P, 10:00-18:00) share `Brewhouse.Gravity` and
`Brewhouse.% of target` (`Gravity / Target OE * 100`). Brew 101's 13:00
reading of 12.0 should give 100.0; recalculating Brew 102 afterwards
rewrites it as 75.0, and the next change on Brew 101 flips it back. On a
fermenter batches cannot overlap or even touch, so every reading and every
value calculated from it falls in exactly one window. A calculation on a
brew goes on a step (Boil on the kettle) or, if every input is a property,
is a calculated property, which is kept per batch and is safe on any
equipment: in the example, with Kettle gravity a property, Brew 101 gets
100.0 and Brew 102 93.75, stably. The cost is the curve: a property is one
number per batch.

The rule in *Batches running side by side* -- no measurements at all on a
batch type on non-exclusive equipment -- already makes this hold, since a
calculated measurement needs a measurement input. The save check keeps it
explicit anyway, for databases from before that rule.

### Rules

- **One writer.** Only the calculation engine writes a calculated
  measurement or property, admins included. `record_tag_value`,
  `update_tag_value`, `delete_tag_value` and `update_event_frame_property`
  refuse it, naming the inputs to correct instead; the web shows the value
  marked *calculated* with no box; a calculated attribute template takes no
  start or end default and cannot be required. To change a result, correct an
  input. A number known some other way (a measured OG, a paper log) goes in a
  separate hand-entered measurement, never an override: overrides make it
  impossible to tell later which numbers were computed.
- **A calculated tag is never shared.** Wiring always creates its own tag:
  adopting an existing tag by name is refused, and so is wiring anything
  else to a calculated one, since the engine replaces the series and would
  wipe the other attribute's readings.
- **Fixed kind.** Calculated is set when the attribute template is created
  and never changes, like `is_property`. To switch, delete and recreate.
- **Timestamp = the input's time.** Each gravity reading gives one ADF value
  at that reading's `observed_at`, so the series is the attenuation curve and
  its last point is the final ADF. A property has no time, so it never
  creates a point of its own.
- **Recalculation replaces the batch's series.** Recorded, corrected or
  deleted gravity in the window, OE set or changed, the batch's start or end
  moved -- each recomputes the batch's whole series and replaces it.
  Batches are small, the result is the same however often it runs, and the
  series always reflects the corrected data. A history of what was believed
  when belongs in a separate log (see *How attribution is recorded*). A
  calculated property has one trigger: a property input set, changed or
  cleared recalculates that batch's value (cleared input = no value).
  Readings and window edits never touch it.
- **The window counts both ends,** as the batch page does: a gravity taken
  at the moment the batch closes still gives an ADF point. On exclusive
  equipment batches cannot touch, so no reading is in two windows.
- **A calculated value goes with what it was calculated for.** Deleting a
  batch takes its calculated readings (and steps' too), though a batch
  otherwise owns no readings: a value worked out for a batch means nothing
  without it. Unwiring a calculated measurement -- deleting it, or the
  equipment -- deletes all its readings first, so its tag goes too;
  otherwise the tag would stand unwired, where nothing keeps it right or
  keeps hands off it. Hand-entered inputs always stay. Wiring a calculated
  measurement onto equipment later (a tag area assigned) fills in that
  equipment's batches; unwiring an input recalculates them without it.
- **Synchronous.** Recalculation runs in the same transaction as the change
  that triggered it: all or nothing, no queue, safe with the operator server,
  admin server and web app writing one SQLite file.
- **Attribution.** Calculated readings and property values have
  `recorded_by_id` NULL; the template's calculated flag says why.
- **Changing a formula recalculates all history,** so one measurement never
  mixes two formulas. Saving a formula fills in past batches.
- **Units are checked when the formula is saved,** not on every reading:
  OE and Gravity in different units is refused.
- **Rounded only where it is shown.** A formula gives far more digits than
  anyone reads (an ADF of 83.05084745762711 %), so a calculated attribute
  takes `decimal_places` (0-6). The engine always stores the full value:
  rounding before storing would carry the error into every later
  calculation and lose it for good. The web shows the value to that many
  places, trailing zeros included (83.10 at 2), rounding half up from the
  number as written, as a person would (2.5 at 0 is 3). Left blank, it
  shows as stored. MCP returns the full value with `decimal_places` beside
  it, and the instructions tell Claude to report to that many places and
  to work out averages from the full values. Only calculated attributes
  take it: a hand-entered value already shows as precisely as it was
  typed. It is set on the attribute rather than on the unit because one
  unit can need two precisions (ADF to 1 place, ABV to 2, both in %). It
  changes only the display, so unlike the formula it can be changed at any
  time and rewrites nothing.

### How it is stored

The formula is text on the calculated attribute template, and a separate
table binds each name in it to a real attribute template by id.

On `event_frame_attribute_templates`, two new columns:

- `is_calculated` (bool, default false): fixed at creation.
- `calculation` (text, nullable): the formula as the admin wrote it, e.g.
  `(OE - Gravity) / OE * 100`. The result's unit is the template's existing
  `measurement_unit_id` (`%` for ADF).

A third, `decimal_places` (integer, nullable), came later: how many places
a calculated value is shown to (*Rounded only where it is shown*).

Database CHECKs: `calculation` is set exactly when `is_calculated` is; a
calculated template is not required, has no start or end defaults, and has
no lookup (it must be numeric); `decimal_places` is set only on a
calculated template, from 0 to 6. Calculated and `is_property` together is
allowed: that is a calculated property, stored in `event_frame_properties`
like any other.

A new table, `calculation_inputs`, one row per name in a formula:

| column | meaning |
|---|---|
| `id` | |
| `event_frame_attribute_template_id` | the calculated template (ADF); CASCADE |
| `variable` | the name used in the formula (`OE`); unique per calculated template |
| `input_template_id` | the attribute template it stands for; RESTRICT |

ADF has two rows: `OE` -> the OE property, `Gravity` -> the Gravity
measurement.

**Why bind names by id rather than match attribute names in the text.**
Renaming Gravity to "Apparent Extract" leaves the formula working, because
`Gravity` is a variable bound to an id. RESTRICT refuses deleting an input
template while a formula uses it (*durable structure refuses*). Finding
which calculations a new reading triggers is an indexed join -- tag ->
wiring -> template -> `calculation_inputs` -- not a parse of every formula
on every write. Each input's unit comes from its template, so a unit
mismatch is caught at save. The cost: after a rename the formula still
reads `Gravity`, so the admin tool and the web list the bindings beside it
(`Gravity = Apparent Extract (°P)`). Ids in the text
(`({7} - {9}) / {7} * 100`, shown with current names) was considered and
rejected: the stored formula is unreadable, and the dependency table has to
be derived by parsing anyway.

**Saving a formula** (service-enforced, in order):

1. Parse it to a syntax tree: numbers, `+ - * /`, parentheses and variable
   names only, never `eval`. The text is stored; it is reparsed when run.
2. Every variable is bound and every binding is used.
3. Each input is on the same batch type, numeric, and not itself calculated
   (the last rule goes when formulas may depend on formulas).
4. The kind fits the inputs (*Two kinds of result*): a calculated property
   has only property inputs; a calculated measurement has at least one
   measurement input (for now exactly one) and its batch type runs on
   exclusive equipment.
5. The inputs' units are compatible.
6. Past batches of that type are filled in.

**Entering one.** The admin tool takes the formula and its inputs by name
and resolves them to ids; `inputs` defaults to each variable naming the
attribute of the same name, so usually only the formula is written. A
name cannot hold a space, so `Batch_size` stands for "Batch size", and
a refused name lists the attributes it could have meant:

```
create_event_frame_attribute_template(
    event_frame_template_id=..., name="ADF", measurement_unit_id=<%>,
    calculation="(OE - Gravity) / OE * 100")
```

`get_event_frame_template` lists calculated properties apart from the
ones entered at start, with their formulas. The configuration workbook is
an intake questionnaire, not an export, so it does not carry formulas.

`calculation_inputs` has two foreign keys into the same table, so its
generated constraint names are long: one more for the Postgres 63-character
note under *Earmarked*.

### Edge cases

| Case | Result |
|---|---|
| OE not set | No ADF; the batch page shows ADF as calculated from Gravity and OE, so the missing input is named |
| OE set later | The whole series appears |
| OE is 0 | No ADF |
| Gravity above OE (early reading, dry hop) | Written as negative: it is what the data says |

### The formula language

Parsed, never `eval`'d. The first slice is arithmetic over the batch's own
properties (single values) and, for a calculated measurement, one
measurement (a series, resolved point by point). Summarising a measurement
into a property (`latest(ADF)` for a final ADF) is deferred: on
non-exclusive equipment it brings the window overlap back, though on a
fermenter it would be safe. Functions across batches (`weighted_average`,
`sum`, `latest` over `incoming`/`outgoing` transfers or `steps`) and
formulas depending on other formulas (a dependency graph, cycles refused at
save) come later, when a case needs them. Real degree of fermentation is a
likely second formula, from the same two inputs.

---

## Earmarked, not yet designed

- **Calculated measurements beyond ADF.** See *Calculated measurements*
  above: functions across batches (volume yield, losses), temperature
  deviation from a setpoint (needs time-weighting -- `tag_value_stats`
  averages samples, so irregular manual readings skew it -- and a bound on
  recalculation over continuous data).
- **Recipe specifications.** Target ranges per brand, enabling
  in-spec/out-of-spec reasoning rather than raw numbers.
- **Postgres / TimescaleDB.** `tag_values` is the high-volume table that will
  eventually justify the move. Note that several auto-generated foreign key
  names already exceed Postgres's 63-character identifier limit; harmless on
  SQLite, but they will be truncated on migration.
- **Staff-authored forms and reports (Claude Artifacts + MCP).** A published
  Artifact can declare the `mcp` capability and call the viewer's connectors
  from the page itself, so a round-entry form or a shift report reads and
  writes Brewery Pi directly, without the data passing through the
  conversation. The plumbing already exists end to end: the deployed
  operator/admin connectors, the capability, and a tool surface covering both
  halves -- `record_tag_value` and the event frame lifecycle for writes,
  `browse_hierarchy` / `get_tag_values` / `tag_value_stats` for reads. Two
  things gated it. **Identity:** forms make writing easy and high-volume,
  which needed sign-in and attribution; both now exist (*Identity and access*
  above). **Distribution:** a page
  declaring `mcp` cannot be shared publicly and each viewer must add the
  connector themselves, so every brewer authors their own page rather than
  the cellar sharing one URL. Worth doing first either way: the MCP tools
  declare no `annotations`, and adding `readOnlyHint` would let read tools
  cache and coalesce while making write tools structurally un-cacheable and
  un-watchable.
