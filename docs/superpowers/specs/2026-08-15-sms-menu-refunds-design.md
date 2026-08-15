# SMS Menu, Tasks over SMS & Refund Requests — Design

## Problem

The SMS menu only covers leave. Two things staff need have no path in:

1. Someone who deletes the task text has no way back to the link that marks it
   done — the link is the only way in, and it is only ever sent once.
2. Money spent out of pocket (parking, supplies, a fuel top-up) is settled by
   word of mouth. Nothing records what was spent, nobody sees the receipt, and
   there is no trail of what was approved.

Staff are on the road with a phone, not at a desk. Whatever we build has to work
from a text message.

## Requirements

1. Texting the number opens a menu covering leave, tasks and refunds.
2. An employee can list their open tasks and get each one's completion link.
3. An employee can raise a refund request with an amount, a reason and a photo
   of the receipt, sent as a picture message.
4. Receipts survive a redeploy and the loss of the box — they are financial
   records.
5. A manager reviews requests in the dashboard and approves or rejects; the
   employee is told the outcome by text.

## Scope

In scope: the menu restructure, the "my tasks" listing, the refund request flow
over MMS, receipt storage on S3, the dashboard review queue, and the
notifications either side of it.

Out of scope: paying the refund (payroll settles it outside Relay), refund
categories or budgets, and any reporting or export. Approving does not move
money; it records a decision.

## Decisions

### Receipts arrive as MMS, not a web upload

Considered texting a signed link to an upload page, reusing the task-link
pattern already in the repo. Rejected: replying to a text with a photo is one
action on a phone the person is already holding, and the link flow costs a page
load, a file picker, and a session. The number is confirmed
`mms.domestic_two_way: true`, so inbound media works today.

The cost is that we accept binary input from the internet. Media is downloaded
server-side with a **10-second timeout**, rejected unless the content type is
`image/*`, and refused above **10 MB** — read in chunks and abandoned once the
cap is passed, so an oversize item is never held in memory whole. Carriers cap
MMS well below that, so the limit only catches something abnormal.

### Receipts live in a private S3 bucket

The box mounts no volume for media, so an upload today lands inside the
container and dies on the next deploy. For a record someone may need at tax
time that is data loss, not a rough edge. `django-storages` and `boto3` are
already in requirements and the instance already has an IAM role, so this is a
bucket, a policy and a settings switch.

The bucket blocks public access and has versioning on. Receipts are served as
time-limited signed URLs, never public objects — a receipt carries a name, a
place and an amount.

Telnyx's own copy is not the store: it is purged after a retention window, so a
URL saved today silently 404s later.

### Amounts are Decimal

Money never touches a float. `DecimalField(max_digits=8, decimal_places=2)`
holds up to 999,999.99, which is far above anything a clinic reimburses by text
and low enough that a fat-fingered amount fails loudly instead of storing
nonsense.

Input is parsed leniently — `$42.15`, `42.15`, `42,15` all mean the same thing —
and then validated: greater than zero, at most two decimal places, under a sane
ceiling. A request that fails validation re-prompts rather than aborting the
conversation.

### The task option lists, it does not complete

Option 4 texts back open tasks with the link each already carries. Marking done
stays on the existing web page, which is where notes are captured and where the
completion flow is already tested. Duplicating completion into SMS would mean
two code paths that must agree about status, notes and timing.

### Refunds reuse the leave queue's shape

The dashboard already has a queue that a manager works through, with a decision
and a note that texts the employee. Refunds follow it: same list-plus-decision
layout, same immediate SMS on decision, same admin alert on arrival. A different
shape here would be a second thing to learn for no gain.

### Who may approve

Approving is a Manager action, matching
`2026-08-13-roles-delegation-design.md`: any authenticated dashboard user may
review and decide. Refunds are not Super-Admin-only — the people who see the
work are the people who approve the spend. Employees never see the queue; they
interact only over SMS.

### Skipping the receipt is allowed, and the manager can chase it

Replying `SKIP` at the receipt step submits the request without an image. A
missing receipt is a conversation for the manager, not a reason to lose the
record of what was spent. The queue shows plainly whether an image is attached.

A request with no receipt carries a **Request receipt** action, which texts the
employee asking for the photo of that specific expense — quoting the amount and
reason so they know which one is meant.

### A manager can ask a question, and the reply lands on the request

Beyond the receipt, a manager often needs one fact before deciding — "which
clinic was this for?", "was this the airport run?". The queue therefore has an
**Ask a question** action: type it, the employee is texted it alongside the
amount and reason, and their reply is recorded against that request.

### The exchange is an append-only thread, not a question and answer field

A pair of `question`/`answer` columns handles one round and then overwrites, so
a second question destroys the first exchange. `RefundMessage` rows instead
record each turn — who, which way, what was said, when — which reads as a
conversation in the queue and matches the append-only trail chosen in
`2026-08-13-roles-delegation-design.md`. Chasing a receipt writes a row too, so
the thread is the whole story of the request.

### A photo is a receipt; a text is an answer

Routing an inbound message needs an order of precedence, because a bare `3`
could be a menu choice or somebody answering "which location?".

1. **Global commands win** — `MENU`, `STATUS`, `HELP`, `EXIT`, `LEAVE`,
   `DROP`. Someone must always be able to escape, whatever is pending.
2. **A live menu flow wins next** — mid leave request, replies belong to it.
3. **Media attaches as a receipt**, to a request awaiting one.
4. **Otherwise, if a question is outstanding, the text is its answer.**
5. **Failing all of that**, the menu, as today.

So a question is answered by free text, and anyone who would rather start over
types `MENU` and gets it. The employee is told as much in the text: *"Reply with
your answer, or MENU for the menu."*

Only one question is outstanding at a time; asking again supersedes the previous
ask and says so in the thread. Answers are accepted for 30 days, the same window
as receipts.

### A chased receipt attaches by state on the request, not by conversation

The obvious implementation is to put the employee back into a menu flow and wait
for the next picture. It breaks in practice: menu sessions live in the cache
with a 24-hour life, and someone asked for a receipt on Friday replies on
Monday, by which time the session is gone and their photo has nowhere to land.

Instead the request itself remembers what it is waiting for (`awaiting` and
`awaiting_since`). An inbound picture from someone who is **not** mid-flow
attaches to their most recent refund awaiting a receipt, within 30 days. That
survives cache expiry, a redeploy, and a reply days later — and the same state
carries an outstanding question.

A picture that matches nothing gets a plain reply explaining how to start a
refund, rather than silence.

## Data model summary

```
RefundRequest
  employee      FK Employee
  location      FK Location (nullable; derived from the employee, as tasks do)
  amount        Decimal(8,2)
  reason        Text
  receipt       ImageField(upload_to="receipts/%Y/%m/", blank=True)   # S3
  status        PENDING | APPROVED | REJECTED   (default PENDING)
  awaiting       NONE | RECEIPT | ANSWER  (what the employee owes us, if anything)
  awaiting_since DateTime (null; when that ask went out — bounds the 30-day window)
  decided_by    FK User (null until decided)
  decided_at    DateTime (null until decided)
  decision_note Text (blank)
  created_at    DateTime
```

```
RefundMessage                       # append-only thread, oldest first
  refund      FK RefundRequest
  direction   ASKED | ANSWERED      # ASKED covers questions and receipt chases
  body        Text                  # the question, the answer, or "receipt requested"
  author      FK User (null when the employee sent it)
  created_at  DateTime
```

Ordering: pending first, then newest. A refund carries its location so the
queue can be filtered per site, the same way tasks and leaves are.

## Flows

**Menu.** Texting anything unrecognised, or `MENU`, returns:

```
📋 RELAY MENU
1 = Request leave      4 = My tasks
2 = Leave status       5 = Request a refund
3 = Cancel a leave     6 = Help
```

Existing commands (`HI`, `LEAVE`, `STATUS`, `DROP <date>`, `EXIT`) keep working.
`EXIT` aborts a refund mid-flow exactly as it aborts a leave request.

**Refund.** `5` → amount → reason → receipt (photo, or `SKIP`) → submitted. The
employee gets a confirmation summarising the amount and reason. Admin contacts
are alerted that a request is waiting.

**Receipt.** An inbound message carrying media, from someone sitting at the
receipt step, is downloaded and attached. A non-image or an oversize item is
refused with a plain reply and the step repeats. Webhook retries are already
deduplicated by message id, so a redelivered picture cannot attach twice.

**Asking a question.** *Ask a question* on a request texts it to the employee
with the amount and reason for context, sets `awaiting = ANSWER`, and records
the ask in the thread. Their reply is stored as the answer, clears `awaiting`,
and shows in the queue under the question.

**Chasing a receipt.** A request with no image shows *Request receipt*. Pressing
it sets `awaiting = RECEIPT` and texts the employee, quoting the amount and
reason. Their next picture — whenever it arrives, with no menu session needed —
attaches to that request and the manager sees it in the queue. Pressing it again
re-sends the ask.

**Decision.** A manager opens Refunds, sees the receipt, and approves or rejects
with an optional note. The employee is texted immediately — refunds are about
money, so the answer does not sit in the batch window.

## Error handling

- **Telnyx media fetch fails or times out:** the request is still created with
  the amount and reason; the employee is told the photo did not arrive and can
  resend. Never lose the request because the image failed.
- **Unparseable amount:** re-prompt with an example. Three failures in a row
  drop out of the flow with the menu, rather than trapping someone in a loop.
- **Unregistered number:** the existing "not registered" reply, unchanged.
- **A picture that matches no request:** replied to with how to start a refund.
  Two people cannot collide here — the match is per employee, newest first.
- **S3 unavailable at upload:** the exception is logged and the request is saved
  without the receipt, flagged in the queue as missing, rather than 500ing at
  someone holding a phone.

## Testing

- Amount parsing: `$42.15`, `42.15`, `42,15`, `0`, `-5`, `abc`, `1e9`.
- Refund state machine: happy path, `SKIP`, `EXIT` mid-flow, re-prompt on a bad
  amount, and the drop-out after repeated failures.
- MMS handling with the download mocked: image stored; wrong content type
  refused; oversize refused; fetch failure still records the request.
- Precedence: with a question outstanding, `MENU` still opens the menu, a leave
  flow in progress still consumes its own replies, a picture still attaches as a
  receipt, and only a plain text becomes the answer.
- Questions: the ask and the answer both land in the thread in order; a second
  ask supersedes the first and both remain readable; an answer after 30 days is
  not attached.
- Chased receipts: a picture with no active session attaches to the request that
  asked for one; it picks the newest when two are open; it ignores requests that
  already have an image or were never chased; beyond 30 days it does not attach
  and the sender is told how to start a refund.
- Menu routing: every option lands in the right flow, and `MENU`/`STATUS` still
  work mid-flow.
- Dashboard: queue lists pending, approve and reject each set status, decider
  and time, and each texts the employee.
- Storage settings resolve to S3 when the bucket is configured and to the
  filesystem otherwise, so tests never reach the network.

## Delivery

Two stages, because the first needs no infrastructure:

1. **Menu + tasks over SMS** — `session.py`, `leave_menu.py`, tests. Ships alone.
2. **Refunds** — model and migration, MMS ingestion, S3 bucket and policy,
   dashboard queue, notifications.

## Risks

- **MMS cost and carrier behaviour.** Picture messages cost more than texts and
  some carriers resize aggressively. Acceptable: receipts are occasional, and a
  resized image is still readable.
- **Media is untrusted input.** Type, size and timeout limits are the guard.
  Storing under a generated name, not the sender's, avoids path surprises.
- **Bucket lifecycle.** Nothing prunes receipts. If retention becomes a
  requirement, a lifecycle rule is the place for it, not application code.
