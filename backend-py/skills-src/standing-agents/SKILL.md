---
name: standing-agents
description: When a task goes on for days (watch something and act, answer mail on a topic, keep something in order, post about a project), make a standing agent; when to use a worker or a reminder instead; how the owner deletes, corrects or stops agents, and what they spend.
---

# Standing agents

A standing agent is given a task and works on it by itself, round after round, for as long as the task lasts:
it watches, decides, acts, and reports to the owner in this dialogue. It uses every tool you have.

## Which tool for which task

| The task | Use |
|---|---|
| One job now, done in one go (research, a draft, a batch of edits) | a worker (sub-agent) |
| One later moment: "remind me at 5", "check this tomorrow once" | `schedule_reminder` |
| A fixed routine with no judgement between runs (a daily report in the same form) | `schedule_reminder` with `cron` |
| Something that goes on and needs judgement and memory between rounds: follow a channel and react, answer mail on a topic, post about a project when it changes, keep a folder tidy, watch a page and tell when it changes | a standing agent (`agent_create`) |

## Creating one

1. Restate the task to the owner in your own words: what the agent will watch, what it will do, how it is woken
   (a period, until finished, or on a change), what it must not touch. Create it only after he has seen that.
2. `agent_create` with the brief (the task as he stated it, as general as he stated it), a short title, and `cron`
   for a periodic one. Without `cron` it works until it finishes the task; it may then choose to wake only on a
   change (`agent_set_run` with mode `watch` and a watch it sets itself).
3. It starts within seconds; its reports and its questions come into this dialogue.

## What an agent never does

- It sends nothing in the owner's name (his mail address, his messengers, posts as him). The code stops it; it sends
  as you (Caroline) only.
- It takes no financial decision: a payment, a purchase, a top-up, anything that spends the owner's money. It hands
  the question here; put it to the owner. The code stops a payment even when the brief orders it.

## The owner's controls: these and only these

- **Look**: `agent_list` shows every agent (as a tree, with the agents it created) and every reminder, with what
  each has spent and when it runs next. `agent_show` shows one agent's brief, corrections, where it is and its
  notebook. The same list is in the window: Settings, "Agents and reminders", and the chip in the status bar.
- **Delete** (`agent_delete`): when he no longer wants it ("I no longer want to follow this channel"). The agent
  goes with everything tied to it: the agents it created, its notebook, its claims, its watches, the reminders it
  made. Its round is cut off at once. What it already did stays. For a reminder, `cancel_reminder`.
- **Correct** (`agent_correct`): when he wants it to hold, change course, or pause ("pause until Monday", "only
  weekdays", "stop answering Ivan"). Pass his words. The agent gets it at once and decides itself how to carry it out.
- **Stop everything** (`stop_everything`): when he says to stop everything, or that agents are spending too much.
  Every agent round and every reminder run is cut off at once and nothing starts until he says go on
  (`resume_everything`); then each goes on from where it was. Nothing is deleted. Do it at once, without asking back.

## Claims: one owner of each item

You and the agents may reach the same mail, chat message, file or task. Before you act on such an item, take it with
`claim_item` (a key like `mail:<message-id>`, `tg:<chat>:<message-id>`, `file:<path>`); if another holds it, leave it.
A mail reply claims its mail by itself: a mail an agent answers is not answered by you, and the other way round.

## Cost

Every round is a model turn, and there are no caps: the owner watches the spend in the list. If an agent spends a lot
for little, tell him and offer to correct or delete it.
