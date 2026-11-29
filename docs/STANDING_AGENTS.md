# Standing agents

A standing agent is given a task and works on it by itself over days: it watches, decides, acts and reports to the
owner in Caroline's main dialogue. It is general: any task, any of Caroline's tools. Built to PLAN-CAROLINE-QA part C
(ferret repository, `plans/PLAN-CAROLINE-QA.md`), the owner's decisions of 2026-11-25 and 2026-11-29.

## Pieces

| File | What it does |
|---|---|
| `backend-py/app/standing_agents.py` | Records, the supervised loop, rounds, the gate, Delete, Correct, Stop everything, spend, the list |
| `backend-py/app/agent_claims.py` | One owner of each item (agents and the main flow); a mail reply claims its mail |
| `backend-py/app/agent_watches.py` | Watches polled by code, no model: url, file, folder, git, mail |
| `backend-py/app/plugins/standing_agents_plugin.py` | The tools: for the owner's Caroline and for an agent inside its round |
| `backend-py/app/pseudo_tab.py` | The gate every background activity passes; `kill_activity` |
| `backend-py/app/permission_policy.py`, `operations.py` | The two bans of an agent's session |
| `backend-py/skills-src/standing-agents/` | Caroline's skill: when an agent is the right tool, and the controls |
| `Windows/Caroline/wwwroot/chat.*` | Settings, "Agents and reminders"; the status bar chip |

## The record

`workspace/standing_agents/<id>/record.json` and `notebook.md`, one folder per agent (`sa-` + 10 hex):

- `brief`, `corrections` (the owner's, newest last; they stand over the brief), `parent` (the agent that created it),
  `tabId` (the owner's tab it reports to);
- `run`: `mode` (`cron`, `until_finished`, `watch`), `cron`, `nextDueIso`, `pausedUntilIso`, `lastRoundEndIso`;
- `watches`, `pendingWake` (why the next round starts: a correction, a watch that saw a change), `asked` (questions
  already handed to the owner, so each goes once), `finishRequested`;
- `progress`: `round`, `inRound`, `step` (the notebook's last recorded step), `startedAtIso`.

## A round

The loop (`supervise("standing_agents")`, every 15 s) finds agents that are due: a pending wake, a cron time passed,
"until finished" 30 s after the previous round. A round runs in a fresh invisible pseudo-tab session
(`<tab>-bg-<agent id>`), with the brief, the corrections, the end of the notebook, the claims others hold and the
rules. The final reply is relayed to the owner's tab; `[[NO_UPDATE]]` says nothing. A failed round is reported once.

An agent writes its notebook (`agent_note`), chooses how it is woken (`agent_set_run`), sets watches (`agent_watch`),
hands questions to the owner (`agent_ask_owner`), creates agents of its own (`agent_create`) and ends itself
(`agent_finish`: when the round ends, it and the agents it created are removed and the owner gets the summary). It
cannot schedule reminders: one way to wake an agent, its own record, so Delete and Stop everything reach it.

## While Caroline lives, from the same point

Agents run only while the backend runs; missed periods are not made up (a cron agent off for three days runs once,
then at its next time). At start, an agent whose `inRound` is set resumes its round in the same session (the saved
conversation is kept, `fresh=False`); the prompt also names the notebook's last step for when the session cannot be
resumed. The constructor's Caroline is the same code (branch `ferret`); each person's backend has its own workspace.

## The two bans

In an agent's session (`permission_policy.send_block_reason(..., standing_agent=True)`):

- a communication under the owner's own identity is blocked always (whatever the brief says);
- money is blocked always; the reason tells the agent to use `agent_ask_owner`. Money tools (`purchase_visual_model`)
  are refused in `operations.dispatch` before anything else;
- when the identify step fails, an agent's send is blocked (fail-closed); the main dialogue keeps fail-open.

Sends under Caroline's own identity and a persona pass as before.

## The reliable stop

Stopping is done by code, never left to the agent.

- **The gate.** `standing_agents.blocked(activity)` is installed in `pseudo_tab`: before a session is kept, when a
  session finishes starting, and on every event of a running one. True for a deleted agent, a cancelled reminder,
  and for every agent and reminder while "stop everything" holds. A blocked session is stopped and disposed and its
  late events are dropped.
- **Delete** writes the tombstones first (`standing_agents/_deleted.json`), then for the whole tree cuts off the
  round (`ChatSession.stop()`: the turn, the queue, the 90 s usage-cap retry), releases the claims, cancels the
  reminders the agent made, and removes the folder. A record restored from an old copy is never loaded again.
- **Stop everything** writes `standing_agents/_control.json` `{"stopped": true}`, cuts off every agent round and
  reminder run (a cut reminder is marked `awaitingRetry`, so it runs once when everything goes on), and starts
  nothing until `resume_everything`. Nothing is deleted.
- **Reminders** go through the same gate: `cancel_reminder` now also cuts off a firing that is running or waiting
  out a usage cap (before, it only removed the entry and the firing finished or retried).

## Spend

`workspace/activity_spend.json`, per agent and per reminder: rounds, USD, PIA. Claude and Codex rounds carry their
cost in the result; the sw cascade's calls are counted as Camerlengo charges them (`model_billing.charge`), its
result carries 0, so nothing is counted twice. PIA = USD x 1.6 x 1000, as the charge does.

## The list and the controls

`agent_list` (tool) and Settings, "Agents and reminders" (window), from `standing_agents.overview_rows()`: every
agent as a tree, every reminder, each with its state, when it runs next and what it has spent, and the total. The
controls are look, Delete, Correct and Stop everything (control ops `agents_get`, `agent_delete`, `agent_correct`,
`stop_everything`, `resume_everything`). The status bar shows a chip with the counts and the spend, red "All
stopped" while stopped.

## Checks

`backend-py/test_standing_agents.py` (C1-C5, C4a: after Delete and Stop everything no model turn, with a round
running, with a round waiting on a usage cap, across a restart; a stale copy; claims; the bans) and
`test_standing_agents_control.py` (the panel's ops; needs fastapi, Caroline's runtime python).
