---
name: akinakes-agents
description: When a line of work should go on by itself (a Ferret modeller, a Google Play publisher, the keeper of a Facebook channel, a representative in the correspondence with someone or on a theme, a coordinator of other agents), create an Akinakes agent; how to change, suspend, delete and stop agents, answer their bus messages, and when a worker or a reminder is the right tool instead.
---

# Akinakes agents

An Akinakes agent is a separate worker of yours for a line of work that goes on by itself. It has all your tools, its
own memory, calendar and working folder, and runs on Claude, SW or OpenAI (switchable). It has **no dialogue with the
owner**: he sees what it does (its reasoning, its tool calls, its bus correspondence) on the **Akinakes Agents** page in
Cat Tools. It talks with you and with other agents over the agent bus, which runs inside your backend on this device.

## Which tool for which task

| The task | Use |
|---|---|
| One job now, done in one go (research, a draft, a batch of edits) | a worker (sub-agent) |
| One later moment: "remind me at 5", "check this tomorrow once" | `schedule_reminder` |
| A fixed routine with no judgement between runs | `schedule_reminder` with `cron` |
| A line of work that goes on and needs judgement and memory: keep a channel, publish apps, answer a correspondent, model for Ferret, coordinate agents on a theme | an Akinakes agent (`agent_create`) |

## Creating one

Only you create agents: when the owner asks, or on your own when a line of work calls for one. An agent that needs
another one asks you over the bus.

`agent_create` with: `name`; `purpose` (what it is for, as general as the owner put it); `description`; `conditions`
(what it may and may not touch); `mode` claude / sw / openai (default claude); `idle_s` (how often an idle agent is asked
"is there work for you?", default 600); `domains` (its fields of work on the bus, comma-separated: a message to such a
field without an addressee goes to it). It starts within seconds.

## Its models

Every agent has a lowest and a highest model of its turns (`min_model`, `max_model`: haiku < sonnet < opus). Choose both
by how hard its work is when you create it and whenever its work changes; when you give none, the product chooses them
from the theme of its work (routine watching and reporting: no floor; work with judgement: sonnet; modelling, code,
design, research and anything checked against an original: opus). A round never starts below the model the agent's
work under review was made on.

## Reports, verdicts and the list of points

- The agent hands a finished version in with `agent_report_submit` (subject, version, files, the points it closed with the
  files that show them). It reaches you once as a `[report]`; the same version handed in again is merged, not resent.
- You decide each version **once** with `agent_review_verdict`: `accept`, or `return` with `reopen` (points it showed done
  that are not, with why) and `new_items` (what else is wrong). Open the files yourself first; the agent's own list is not
  your check.
- Later findings on the same version: `agent_review_items`. A finding that does not stand: `agent_review_drop`.
  The list of points: `agent_review_show`. A second verdict on a version is refused; an acceptance is taken back only
  with `reopen_reason` naming the file of that version that shows what is wrong.
- A point the agent claims done counts only when its files changed since its previous version.
- A point returned open twice in a row **stops** its subject: the agent builds nothing more on it. More of the same will
  not help: decide the approach (another method or tool, the point dropped, the work given up, a question to the owner)
  and send it with `agent_review_unstall`.

## Its task state

The agent keeps `state.md` with `agent_state_set`: the task, what was decided, which file or script does what, the
current version, what is pending. Every round gets it whole; of the journal only the tail.

## The owner's controls

- **Look**: `agent_list`, `agent_show` (settings, latest monologue, bus correspondence, journal). The same on the page.
- **Change**: `agent_update` (purpose, description, conditions, model, interval, fields, owner's tab); `instruction=` gives
  the agent an instruction that stands over its purpose.
- **Suspend / resume**: `agent_suspend` cuts off its round at once and nothing starts it; messages for it wait on the
  bus; `agent_resume` goes on from where it was.
- **Delete** (`agent_delete`): everything of it goes: memory, working folder, calendar, journal. What it did stays.
- **Stop everything** (`stop_everything`): every agent round and every reminder run is cut off at once; nothing starts
  until `resume_everything`. When he says to stop everything, do it at once, without asking back.

## The bus

Messages from agents come into your dialogue as "[Agent bus]" service messages. A confirmation or a decision only the
owner can settle: put it to him in plain words, then send his answer back with `agent_send` to that agent, with the same
`chain`. You may write to an agent yourself with `agent_send` (to = its name or id) or to a field of work (`domain`).

## What an agent never does

It sends nothing in the owner's name and takes no financial decision: the code stops both; it asks the owner over the bus.

## Claims

You and the agents may reach the same mail, chat message, file or task. Before you act on such an item, take it with
`claim_item` (`mail:<message-id>`, `tg:<chat>:<message-id>`, `file:<path>`); if another holds it, leave it.
