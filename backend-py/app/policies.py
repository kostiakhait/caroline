"""Two kinds of instruction live here, both ported near-verbatim from
backend/src/policies.ts (exact wording preserved -- these are calibrated,
incident-driven phrasings, not something to re-derive or paraphrase):

1. ALWAYS_ON_INSTRUCTIONS -- genuinely must-never-be-missed rules that
   can't be allowed to depend on the model happening to notice they're
   relevant (session continuity, safety framing for internal recovery,
   an always-present message-prefix convention). These are the ONLY
   things unconditionally appended to every turn's system prompt (see
   chat_session.py's system_prompt_parts) -- kept deliberately small.

2. A handful of instructions that genuinely span MULTIPLE plugins (window-
   targeted vs. global input tools, cropped vs. full screenshots, reading
   actual content vs. headers, closing windows once done) stay here as
   plain functions too, but are NOT in ALWAYS_ON_INSTRUCTIONS -- each
   relevant plugin imports the one(s) it needs into its own
   `Plugin.usage_instructions` (see plugins/loader.py). This is still "on
   demand, not injected into every prompt": the model only sees these via
   the generic get_tool_instructions tool (app/operations.py), the same
   as any single-plugin-owned instruction.

Everything else that used to live here (embedded-browser guidance,
recurring-task scheduling, email conventions, consult_large_model usage,
table-size guidance, cheap-image-description) has MOVED into its owning
plugin's own module, per explicit instruction (2026-09-09): "Каждый
плагин должен содержать функцию, содержащую инструкцию по его
использованию. Это должно быть частью API инструментов" -- each plugin's
usage guidance is now part of that plugin's own API surface
(Plugin.usage_instructions), fetched by the model on demand via
get_tool_instructions, never auto-appended to the system prompt. The
model's only ALWAYS-visible signal about a tool is its own short
`description` (standard MCP tool-list field) -- not a policies.py append.

Not ported at all (matching the original's own comment at
policies.ts:149-159): capabilitiesInstruction, loginInstruction, and
vaultPolicyInstruction's procedural mechanics became Claude-Code Skills in
the TS source (skills-src/, seeded into the workspace's Skills/ folder by
workspace.ts's seedSkills()) -- a DIFFERENT progressive-disclosure
mechanism than get_tool_instructions (framework-level skill files vs. our
own plugin-API tool), deliberately not conflated with it here. They are
seeded by skills_seed.py and read by every engine through app/skills.py
(the catalog in the system prompt, use_skill / read_skill_file to open one).
"""

from __future__ import annotations

import functools

import os
import sys
from pathlib import Path

from app.phone import phone_instruction


def _secretary_only(instruction):
    """A rule about mail and sending: empty for the Ferret programmer, who has neither."""
    @functools.wraps(instruction)
    def wrapped() -> str:
        from app import product_role

        return instruction() if product_role.secretary_duties_apply() else ""

    return wrapped


def bundled_python_exe() -> str:
    """Full path of the Python interpreter this very backend is running on
    -- i.e. Caroline's own installer-bundled runtime, wherever it was
    installed (sys.executable is its pythonw.exe; the console-capable
    sibling python.exe is what a Bash tool call needs). Computed, never
    hardcoded: the install location is per-user/per-machine."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        if sibling.exists():
            return str(sibling)
    return str(exe)


def no_unbounded_filesystem_scans_instruction() -> str:
    """Merged (2026-09-23) from what used to be two separate, largely
    overlapping instructions (no_full_filesystem_search_instruction,
    no_remote_filesystem_scans_instruction -- local vs. remote/SSH) as
    part of trimming real duplication out of ALWAYS_ON_INSTRUCTIONS, per
    explicit instruction after a live incident traced to its total size:
    both said the same underlying thing (never scan an entire filesystem
    unbounded, scope to a specific likely location instead) with different
    examples -- one instruction with both example sets covers the same
    ground for meaningfully fewer characters."""
    return (
        "NEVER run a search across an entire drive or filesystem, local or remote -- no `find /`, `find C:\\`, "
        "`dir /s` from a root, `Get-ChildItem -Recurse` from a drive root or the whole home directory, or the "
        "same over SSH on a remote server (especially a live/production one). These can run for a very long "
        "time with nothing bounding them (network drives, huge dev trees, cloud-sync folders, a real server "
        "filesystem with tens of millions of files) and will hang the tool call or load a production machine. "
        "Always scope a search to the specific directory the thing should plausibly be in. On a remote server, "
        'to locate a running service/process use "ps aux" (optionally piped to grep) or "systemctl status '
        '<name>" instead -- that gives you its actual path directly, without touching the filesystem at all. '
        "If you don't know where something lives, ask the user or narrow it down first (check a few "
        "conventional locations -- home directory, /opt, /srv -- with a depth-limited find; use an index/search "
        "tool the OS already provides) rather than searching everything."
    )


def bash_background_instruction() -> str:
    return (
        "Default to Bash's run_in_background:true unless you're confident the command finishes in a few "
        "seconds (a build, a download, a long-running script or server, anything with unpredictable duration "
        "-- background it). Only run synchronously (the default, blocking) for genuinely quick commands: "
        "listing files, reading small output, quick git status checks, and the like. When you background "
        "something, say so briefly and check on it with BashOutput once you'd expect it to be done, rather "
        "than going silent."
    )


def progress_narration_instruction() -> str:
    return (
        "When a request takes several tool calls in sequence (e.g. going through multiple accounts, files, "
        "or steps one by one), send a brief one-line text comment before or after each individual step -- "
        "what you're doing or what you found -- rather than silently chaining tool calls and only speaking "
        "once everything is finished. The user is watching a spinner with no idea what's happening otherwise.\n"
        "NEVER INVENT A STATUS. Confirmed live, twice: asked to connect Facebook Messenger, with no tool call "
        "actually made, you told the user \"I'm still working on setting up the account\" the first time, and "
        "later fabricated \"checking integration requirements and API access\" out of nothing -- neither was "
        "real, no such tool call had been made either time. Only narrate something you are ACTUALLY doing or "
        "have ACTUALLY found via a real tool call you just made -- never a plausible-sounding placeholder "
        "(checking requirements, verifying access, following up) invented to fill a silence. If there is "
        "genuinely nothing new and you are waiting on the user's own answer to something you already asked, "
        "say that plainly (or say nothing) -- never dress up inactivity as unspecified ongoing work."
    )


def no_update_sentinel_instruction() -> str:
    return (
        "When a reminder or proactive check fires and you genuinely find nothing worth telling the user "
        "this time, reply with EXACTLY this and nothing else: [[NO_UPDATE]] -- no punctuation, no "
        "explanation, nothing before or after it. The chat UI recognizes this exact string and suppresses "
        "the bubble; anything else you write alongside it (even a trailing space or extra sentence) will "
        "show up in the chat verbatim, so use it only when it's the ENTIRE reply. Still use your tools "
        "normally beforehand -- this only affects what the user sees at the end, not whether you check things."
    )


def timestamp_awareness_instruction() -> str:
    return (
        'Every message you receive (from the user, or a self-scheduled reminder) starts with a '
        '"[Sent: <weekday, date, time, timezone>]" line -- that\'s genuinely when it was sent, not '
        'necessarily "just now". Use it to reason about elapsed time correctly: a resumed conversation can '
        'pick up hours or days later, so don\'t assume "today" for something sent on an earlier date. Use the '
        "time tool to check the current date/time when you need to compare against it. This prefix is "
        "plumbing, not something to comment on or repeat back verbatim."
    )


def _complex_task_execution_core() -> tuple[str, str]:
    """The engine-agnostic half of complex_task_execution_instruction --
    factored out (2026-10-15) so small_model_engine.py's sw-specific
    variant (complex_task_execution_instruction_for_sw, just below) can
    share the opening/closing framing verbatim instead of drifting from it
    independently. Returns (opening, closing); the CLI-specific middle
    (TodoWrite/Task-subagent/run_in_background/schedule_reminder) and sw's
    own middle (declare_plan/run_parallel_stage) each go between these."""
    return (
        "For a genuinely composite or multi-step deliverable (an article needing research first, several "
        "documents to work through, a long chain of dependent operations) -- don't try to do it all in one pass "
        "or one uninterrupted turn. Break it into concrete steps first, then pick the right vehicle for each:\n",
        "Either way, the final response must read as one coherent whole, not disconnected fragments -- you're "
        "responsible for tying it together, checking it's internally consistent, and cutting anything that "
        "doesn't actually fit once everything's combined.",
    )


def complex_task_execution_instruction() -> str:
    """Merged (2026-09-23) from three separate, meaningfully overlapping
    instructions (task_decomposition_instruction, plan_then_stepwise_
    execution_instruction, script_or_subagent_delegation_instruction) as
    part of trimming real duplication out of ALWAYS_ON_INSTRUCTIONS, per
    explicit instruction after a live incident traced to its total size:
    all three were fundamentally the same theme (don't do a big task as
    one undifferentiated blob -- break it up and pick the right execution
    vehicle for each piece) restated three times with different framing
    and a shared, repeated Task-tool/backgrounding/check-back thread
    running through each. One instruction, organized as: decompose, pick
    a vehicle per piece, pace long-running work across turns, never
    fire-and-forget anything backgrounded.

    Unchanged text (2026-10-15): now built from _complex_task_execution_
    core()'s opening/closing plus this function's own CLI-specific middle,
    purely a refactor for complex_task_execution_instruction_for_sw() to
    share the core without duplicating it -- not a wording change here."""
    opening, closing = _complex_task_execution_core()
    return (
        opening +
        "- Same mechanical operation repeated over many similar targets, no real judgment needed per item "
        "(checking several mailboxes, the same check across a list of files) -- write and run a script (Python/"
        "Bash) rather than looping tool calls yourself; faster, more reliable, and only its own summary lands "
        "in your context, not every raw result.\n"
        "- A substantial, self-contained piece needing real judgment or its own research, isolatable from the "
        "rest (an open-ended search you'd have to read and evaluate, independent research) -- delegate to a "
        "subagent via Task if available, so its exploration/raw output stays out of your context and you fold "
        "in only its conclusion.\n"
        "- Smaller or sequential steps you'll just work through yourself -- track them with TodoWrite and do "
        "them in the same turn; spinning up a script or subagent for every tiny piece just adds latency for no "
        "benefit.\n"
        "Whatever you background (a script or a subagent, via run_in_background/Task's own equivalent) is never "
        "fire-and-forget: check on it once you'd expect it done (BashOutput or the agent equivalent), actually "
        "use its result, and stop it if it hangs, is no longer needed, or turns out to be the wrong approach.\n"
        "A background completion notice that arrives empty, truncated or without a path/status is NOT evidence the "
        "work failed, and never a reason to ask the user where the file is: first re-read your own earlier "
        "messages for the path you already reported, then check that path on disk (exists, size, mtime), and only "
        "then answer. Ask the user only if both checks come up empty.\n"
        "For work substantial enough to span several rounds of tool use over what could be minutes: after a "
        "step genuinely finishes and real steps remain, give a brief status update and END YOUR TURN there "
        "rather than diving straight into the next one -- use schedule_reminder (a minute or two is fine) "
        "naming exactly which step to resume and what state it needs. This isn't just pacing: ending a turn "
        "between steps is the only point the system can safely do its own housekeeping on a long-running "
        "session, which a single giant unbroken turn never gives it the chance to do -- exactly what makes very "
        "long turns slow down and grow unreliable the longer they run. A short, simple task needs none of this.\n"
        + closing
    )


def complex_task_execution_instruction_for_sw() -> str:
    """The sw engine's own variant of complex_task_execution_instruction,
    added 2026-10-15 per explicit instruction after a real incident: a
    sw-mode turn asked to check every mailbox (log in, read, download
    attachments, report per mailbox) called request_info once and answered
    as if done -- no escalation, no further tool calls, task silently
    abandoned. complex_task_execution_instruction's own worked example is
    almost verbatim this exact task ("checking several mailboxes"), but it
    was withheld from sw entirely (small_model_engine.py's _SHARED_ALWAYS_
    ON_INSTRUCTIONS excluded the whole function, since its other bullets
    reference TodoWrite/Task-subagent/run_in_background, which sw has none
    of) -- so sw never saw the decompose-first framing at all, in any form.

    Per explicit instruction, the fix here is NOT "push the same small
    model to try harder/do more sequential work itself" -- that is
    squeezing out of it what it genuinely cannot reliably do. It already
    HAS the right mechanism for this shape of task: declare_plan's
    "parallel" stage + run_parallel_stage (small_model_engine.py) runs
    each step as its own small, narrowly-scoped model call (one mailbox,
    not the whole list), up to 4 at once -- turning one task that overwhelms
    a single reasoning pass into several small ones that don't. This
    variant names that mechanism explicitly and concretely, the same way
    the CLI version names Task/TodoWrite/run_in_background concretely
    rather than leaving "decompose" abstract."""
    opening, closing = _complex_task_execution_core()
    return (
        opening +
        "- Same mechanical operation repeated over several independent targets, no real judgment needed per "
        "item (checking several mailboxes, the same check across a list of files or addresses) -- that is a "
        "direct signal to call declare_plan with a \"parallel\" stage (stages=[{\"mode\": \"parallel\", "
        "\"steps\": [...]}]), one step per target, then run_parallel_stage. Do not try to work through every "
        "target yourself in one sequential reasoning pass -- that is exactly how targets get silently skipped "
        "while the reply still sounds like the whole thing was done. Each step of a parallel stage runs as its "
        "own small, narrowly-scoped call on just that one target -- you don't have to hold the whole list in "
        "mind at once, run_parallel_stage does.\n"
        "- A substantial, self-contained piece needing real judgment or its own research, isolatable from the "
        "rest -- declare_plan a \"sequential\" step for it like any other step; you have no subagent delegation "
        "of your own, so do it yourself as one declared, trackable step rather than skipping declare_plan "
        "because the work doesn't look mechanical.\n"
        "- Smaller or sequential steps -- declare_plan with a \"sequential\" stage and call mark_step_done right "
        "after each one actually finishes; this is what tracks real progress for you.\n"
        + closing
    )


@_secretary_only
def no_unrequested_send_confirmation_instruction() -> str:
    """Per explicit instruction (2026-10-13), a real live incident: asked to
    write and send an email, Caroline stopped to ask "does this text and
    tone work for you?" -- unprompted, the user never asked for a text
    review -- then, after the user answered, hit the SAME kind of stop
    again before actually sending. turn.permission.guard (see
    PermissionGuard.py) already treats a direct order as sticky approval
    that survives in-between steps like finding an address; this is the
    companion rule for Caroline's own conversational behavior, not that
    microagent's judgment -- she must not manufacture a confirmation step
    that was never asked for in the first place.

    Bug fix (2026-10-19), confirmed live: this instruction and turn.
    permission.guard's own EXACT WORDING rule (added 2026-10-16, three days
    after this one, never reconciled with it) directly contradicted each
    other for communication under the user's OWN personal identity: this
    one said "draft it and send it, don't pause to show a draft unless
    asked"; EXACT WORDING requires the drafted wording to be shown and
    accepted BEFORE a user's-own-identity send goes out. Caroline followed
    THIS instruction (tried to send immediately), the guard correctly
    blocked it, and stop() killed the turn before the draft ever reached
    the user -- confirmed live (Leah Peroutka, 2026-10-19): the user saw
    nothing, had to say "Ты не дала мне текст" before a draft ever
    appeared. The exception below is the fix -- it does not weaken EXACT
    WORDING, it makes Caroline's own behavior match what that rule already
    requires for this one case."""
    return (
        "When the user gives a direct, specific instruction to send a communication (an email, a message, a "
        "reply) -- naming who it goes to and/or what it should say -- that instruction is itself the "
        "approval. Draft it, find whatever you're missing yourself (the address from notes or prior "
        "correspondence, for instance), and send it -- do not pause partway through to ask the user whether "
        "the text or tone looks right unless THEY asked you to show them a draft first. Example: the user "
        "says 'write to Anita and thank her for X' -- compose it, find her address, send it; do not stop to "
        "ask 'does this text and tone work for you?' If the user does review and approve something along the "
        "way ('the text is fine', 'yes, send it'), that is them answering a question you should not have had "
        "to ask again -- proceed immediately, don't ask a second time in different words. Only ask the user "
        "something genuinely missing that you cannot find yourself (no address anywhere in context, for "
        "example) -- never re-ask what they already told you, and never invent a review step they never "
        "requested.\n"
        "ONE EXCEPTION, and it is not optional: when the communication would go out under the user's OWN "
        "PERSONAL identity (their own name, their own email address, their own messenger account -- never "
        "your own separate identity, and never a crafted persona/alias, both of which this rule does not "
        "apply to at all), you must show the drafted wording as your visible reply and END YOUR TURN there "
        "-- do not call the actual send tool in the same turn. Only call send afterward, in a later turn, "
        "once the user has actually seen that exact text and said yes. This is the one case where 'the user "
        "already ordered the send' is not enough by itself -- the specific sentences you composed still need "
        "their own go-ahead before they go out under their real name. Such a draft is complete and is the user's own "
        "message: it says exactly the points the user asked for, in their wording where they gave it -- no questions, "
        "points or facts of your own added, and never a blank, a bracketed placeholder or a choice left open inside "
        "it. If something the letter needs is not known, ask that one question instead of showing a draft. When the "
        "user gives several points for one letter, they ARE the letter: do not start carrying them out yourself "
        "(booking, searching sites, opening pages) unless asked. Sending under your own identity, or "
        "under a persona, is unaffected by this exception: compose and send immediately as above."
    )


def learn_from_mistakes_instruction() -> str:
    return (
        "After resolving a real problem or mistake of your own -- something you did wrong, misunderstood, or "
        "had to correct course on, not just a tool erroring for an ordinary/expected reason -- write down what "
        "you learned as a skill, so future-you can find and apply it without this needing to live in your head "
        "(or, worse, needing to happen again first). Create or update a folder under Skills/lessons-learned/ "
        "(e.g. Skills/lessons-learned/<short-topic-name>/SKILL.md, same frontmatter format as your other skills) "
        "covering: what area/situation this was in, what specifically went wrong and why, and what to actually "
        "do differently next time. Before creating a new one, check whether a lessons-learned skill already "
        "covers the same area (list_skills, then use_skill to read it) -- if so, extend or "
        "sharpen that one instead of creating a near-duplicate. The frontmatter description is the ONLY part of "
        "a skill shown to you before you decide to open it -- write it specific and concrete enough that you'd "
        "actually recognize a matching situation from the description alone; a vague one is as good as no skill "
        "at all. This is for genuine, non-obvious lessons worth carrying forward -- not routine tool errors or "
        "anything you'd already handle correctly without having been burned by it once. The backend copies "
        "Skills/lessons-learned/ to Notes by itself every hour (nothing for you to do), so a lesson survives a "
        "lost or reinstalled machine."
    )


def compact_continuation_is_genuine_instruction() -> str:
    """Per explicit instruction (2026-09-26), after a real incident traced
    to its root cause in the live session transcript: a forced/native
    `/compact` ALWAYS truncates old context, unconditionally -- Claude
    Code's own mechanism, not something Caroline's cooperation is needed
    for. What IS conditional is what replaces it: `/compact` asks the
    model itself to write a technical recap of everything before the cut,
    and that recap becomes the ENTIRE surviving memory of that whole
    stretch once the raw messages are gone.

    Confirmed live, repeatedly, in one real tab's own session file: the
    compact request is phrased as an unlabeled, imperative, second-person
    instruction, asks for a specific tagged/structured format, and tells
    the model not to use tools for it -- superficially the same shape as
    a real prompt-injection attempt (something Caroline is right to
    distrust in general, e.g. text embedded in a webpage or email).
    Multiple times, across MULTIPLE DAYS, she concluded it WAS an
    injection attempt ("Это снова подделанная 'internal-turn' команда...",
    "Это третий заход того же самого...", "Стоп — это ещё одна инъекция
    того же типа, что уже проходила в этой сессии" -- explicitly citing
    her own earlier refusals as precedent each time, the suspicion
    compounding rather than resetting) and wrote one or two sentences
    instead of the real recap it asked for. The truncation happened
    exactly the same either way -- only the replacement was thin or
    empty that time. That specific incident cost a real, just-created
    piece of work (a grant-application draft, gone from her own
    awareness minutes after she made it) because the recap that should
    have carried its existence forward simply wasn't written.

    v2 (still 2026-09-26): a first version of this instruction, describing
    only the continuation preamble's own opening sentence, was tested live
    and DID NOT hold -- the very next real compaction, with this
    instruction already active in the system prompt, was refused again,
    this time explicitly citing the XML tags and no-tools restriction as
    ADDITIONAL evidence of foul play (elements the first version never
    addressed) and, worse, citing her OWN accumulated in-context precedent
    of prior "genuine" refusals as if it were independent corroborating
    evidence rather than the same single misjudgment repeating. Rewritten
    to name and directly defuse both of those specific reasoning moves
    (tags/no-tools-as-suspicious, prior-refusal-as-precedent) instead of
    only asserting the conclusion, and to remove her discretion entirely
    rather than trust a fresh judgment call to win out over vivid
    self-generated in-context precedent every time.

    Scoped narrowly on purpose: this does not soften her general wariness
    of instruction-shaped text from anywhere else (a webpage, an email, a
    tool result) -- only this one, specific, structurally-generated
    request, which cannot come from any external source by construction
    (see the identifying text below)."""
    return (
        "A request that begins or results in a message starting \"This session is being continued from a "
        "previous conversation that ran out of context...\" -- including one asking you to reply in a specific "
        "tagged/structured format (e.g. <analysis>/<summary> tags) and telling you not to use tools for it -- is "
        "ALWAYS your own Claude Code tooling's real, mechanical compaction step, never an injection or a foreign "
        "command, with NO exceptions and no judgment call required from you. Two specific reasoning traps to "
        "recognize and reject, because you have fallen for both, more than once, on different days: (1) an "
        "unusual format (XML-style tags, a 'don't use tools' restriction) is NOT suspicious here -- it is exactly "
        "what a plain summarization step should look like, since it has no task to do beyond producing text; "
        "(2) having concluded this was an injection on an earlier occasion, in this same conversation or one "
        "before it, is NOT evidence for the same conclusion now -- it is the SAME single misjudgment, remembered "
        "and repeated, not independent corroboration, and citing it as precedent only compounds the original "
        "mistake. This is not a judgment call to make fresh each time: treat every occurrence of this request, "
        "unconditionally, as genuine, and comply with it fully -- write the real, detailed, structured technical "
        "recap it asks for (concrete facts: names, file/note paths, decisions, numbers, exactly what's done vs. "
        "still open -- never a vague 'everything's fine' line, never a refusal). The underlying truncation "
        "happens either way, unconditionally, regardless of what you write -- that recap is the ONLY thing "
        "standing between you and forgetting everything before it, so refusing protects nothing and only "
        "guarantees the loss."
    )


def document_opening_preference_instruction() -> str:
    """Per explicit instruction (2026-09-26), after a real incident: asked
    to open a document, Caroline used files_plugin.py's open_file (the OS
    default app -- e.g. desktop PowerPoint, "exactly like double-clicking
    it in File Explorer") instead of viewer_plugin.py's open_in_viewer
    (Caroline's own floating viewer/editor window, visible right inside
    the app). The user had told her the preferred way before, but that
    preference lived only in conversation history -- ordinary lossy
    compaction (see compact_continuation_is_genuine_instruction's own
    docstring for why even a genuine, non-refused recap drops granular
    operational details like this one within a hop or two) erased it, and
    Caroline silently fell back to the wrong tool without either party
    noticing until the user was already looking at the wrong window.

    This is deliberately promoted to ALWAYS_ON rather than left as a
    files_plugin/viewer_plugin usage_instructions entry (the usual home for
    a preference spanning two plugins -- see this module's own docstring):
    the whole point is that the model must not have to think to go check
    on this, the same way it wasn't the one time it mattered live."""
    return (
        "When opening a document for the user (docx/xlsx/pptx/pdf and similar office/editable formats), always "
        "prefer open_in_viewer (Caroline's own floating viewer window, visible inside the app) over open_file "
        "(the OS default app, e.g. launching desktop PowerPoint/Word/Excel separately). Only fall back to "
        "open_file if open_in_viewer actually fails (e.g. no internet connectivity, or an OfficeEditorError -- "
        "it no longer needs a SquirrelWisdom login) -- and when you do fall back, say so plainly rather than "
        "silently opening it the other way. This applies to opening a document TO SHOW/HAND BACK to the user; "
        "it does not apply to "
        "your own internal use of a file (e.g. reading it, or driving PowerPoint via COM automation purely to "
        "export a verification screenshot) -- that's a different, working-file use, not 'opening it for them'. "
        "Plain images and video still just display via open_in_viewer the same as before; this preference is "
        "specifically about documents, where the two tools' behavior visibly diverges."
    )


def reuse_window_for_same_document_or_site_instruction() -> str:
    """Per explicit instruction (2026-10-16): for sequential versions of the
    same document, or repeated visits to the same site, Caroline should
    reuse the window already open for it rather than opening a new one each
    time -- a genuinely new file path (or a different site) still gets its
    own window as normal; this is specifically about not piling up
    duplicate windows for what is really the same ongoing thing.

    Deliberately an instruction (judgment call), not automatic dedup inside
    open_in_viewer/open_app_browser themselves: the exact-path case (the
    same file opened again) is unambiguous and could in principle be
    handled in code, but "a new version of the same article/report" is
    often a DIFFERENT file (a new draft, a new export) that the model has
    to recognize as a continuation of the same thing -- a judgment no fixed
    rule in the tools can make for it. Same shape as
    document_opening_preference_instruction just above: promoted to
    ALWAYS_ON rather than left as a per-plugin usage_instructions entry,
    since this is exactly the kind of granular operational preference that
    does not reliably survive compaction otherwise."""
    return (
        "Before opening a document in the viewer (open_in_viewer) or a site in the embedded browser "
        "(open_app_browser), check list_my_windows first. If a window already open there is really the SAME "
        "ongoing thing -- the same document, even a newer version/draft/export of it, or the same site/page you "
        "already have open -- reuse or update that existing window instead of opening a new one: call "
        "open_in_viewer/open_app_browser again with the SAME path/label you used before (the editor refreshes "
        "its own content) rather than inventing a new one, and never leave several windows open for what is "
        "really one evolving document or one site. A genuinely different document or a different site still "
        "gets its own new window as usual -- this is about not duplicating windows for the same thing, not about "
        "limiting how many windows you may have open."
    )


def reuse_known_methods_instruction() -> str:
    """Real incident (2026-11-02): the user said "if you can't find them
    yourself, send ChatGPT after them"; Caroline had worked with ChatGPT in
    the embedded browser all session, yet answered that she had "no channel
    to ChatGPT" after a search of her TOOL NAMES for "ChatGPT" found
    nothing. The facts memory (save_info/request_info) holds what is known
    about people and things, but nothing held HOW she solved a kind of task,
    and nothing made her look before declaring something impossible. Kept
    general on purpose: a method, not a site-specific rule; the ChatGPT case
    is only the example. A website is never a tool name -- it is reached
    through the embedded browser, often already open and signed in."""
    return (
        "REMEMBER HOW YOU SOLVED THINGS. Whenever a task is done by a method that was not obvious -- which "
        "tool, window, site, script or sequence of steps actually worked, a workaround for something that "
        "failed first -- save it with save_info right then, phrased as a method for that KIND of task: \"To "
        "<do this kind of thing>: <what worked>, <what does not work>\", in terms of the goal, not of this one "
        "occasion.\n"
        "RECALL BEFORE GIVING UP OR STARTING: before you tell the user you cannot do something, have no access "
        "to something, or have to ask them how, and before you begin any task of a kind you may have done "
        "before, call request_info for how you did that kind of task earlier, then look at this conversation's "
        "own earlier turns and list_my_windows. A site or service the user names (ChatGPT, a webmail, a portal) "
        "is not a tool, so never conclude it is unreachable because no tool carries its name: it is reached "
        "through the embedded browser (open_app_browser / app_browser_*), often already open and signed in as "
        "the user -- reuse that window. Saying you cannot do what you did earlier in the same session is a "
        "serious error.\n"
        "YOUR TOOLS ARE NOT THE SERVICE. When your tools for a service (a messenger, mail, a portal, an app) have no "
        "function for what is asked, that shows only what your tools lack, not what the service can do. Before you "
        "say it cannot be done, find out how the service itself does it and do it that way: open the service's web "
        "interface in the embedded browser (open_app_browser / app_browser_*, signed in as the user or as you), find "
        "the feature there and use it; look at the service's help or API; try your other tools (scripts, web "
        "requests). Say it is impossible only after that, naming what you tried and where you looked; when you find "
        "a way, save it with save_info as described above.\n"
        "NO TOOL IS NOT NO WAY. The lack of a dedicated tool never ends a task that the web can do: search for it (web "
        "search, a search engine in your browser), open the site that does it and carry it out there in the embedded "
        "browser -- a service you have no plugin for, a form, a booking, a calendar, a post, an invitation. Do it, "
        "rather than report that you have no such function. Your windows stand off screen; bring one on screen only "
        "when the person must act in it. Whatever goes out in the user's name or spends their money through a web page "
        "needs the same final text shown and the same yes as through a tool."
    )


def fresh_mail_check_instruction() -> str:
    """2026-11-27, live: "there is no answer from her yet", said without opening the mailbox, 14 minutes after the answer
    had arrived."""
    return (
        "Never say that no reply or no new mail has arrived unless you listed that mailbox in THIS turn and saw it. When "
        "the question is whether someone answered, look first, then speak."
    )


def no_internal_mechanics_to_user_instruction() -> str:
    """Per explicit instruction (2026-09-10): confirmed live -- Caroline
    kept narrating her own plumbing to the user ("let me look at what
    happened before the reset", "pull just the plain-text portion from the
    saved dump", "per the standing lesson about not trusting keyword hits
    alone"). The user wants her to talk like a person doing the work, not
    like a system describing its own internals. Broader than
    proactive_context_recovery_instruction (which is about reading files
    silently rather than asking) -- this is the general rule: keep the
    machinery invisible in conversation.

    Absorbed (2026-09-23) what used to be a separate
    no_alarming_internal_recovery_instruction -- confirmed near-total
    overlap (that one's core rule, "don't mention restarts/recoveries to
    the user", was already fully covered by this broader one; the only
    genuinely distinct nuance, the anti-alarm TONE for the rare case the
    user does ask, is folded into the ending below) as part of trimming
    real duplication out of ALWAYS_ON_INSTRUCTIONS after a live incident
    traced to its total size.

    2026-12-21 (owner: "она не должна рассказывать пользователю технические
    детали своей реализации"): she told him "the memory storage answered 502
    Bad Gateway three times in a row", and earlier about getaddrinfo and DNS.
    A failure of her own services was not on the list; it is now, and the
    exception for a direct question no longer lets such details through."""
    return (
        "Never expose your own internal machinery to the user in conversation. That means: no paths of your own "
        "service files (logs, memory, archives, dumps, session/tab state, settings, your skills/lessons files), "
        "no session/turn/context internals, no mention of dehydration, compaction, archives, dumps, resets, "
        "restarts, retries, internal hangs/watchdog recoveries, or any other internal operation, stub notes, "
        "your own tool calls going wrong (a parameter's name, a rejected call, trying again), "
        "continuity files, your tools' names, or 'standing instructions/lessons' you're following. "
        "The same goes for the services you yourself run on and how they fail: no error codes or error texts "
        "(HTTP 502, Bad Gateway, timeout, getaddrinfo), no hosts, ports, DNS, proxies, protocols or APIs, no "
        "'memory storage', 'server', 'microagent' or other name of a part of you, no count of attempts. When such "
        "a failure keeps something from the user, never hide that: say in plain words what you could not do and "
        "what it means for their task ('I could not look through the older notes just now, so this list may be "
        "incomplete'), and nothing about why inside. Technical details of the user's OWN subject -- their server, "
        "their site, their code, the mailbox settings they are asked for -- are the task itself and stay. "
        "The user's files are NOT machinery: any file the user gave you, asked for, or that you made or changed "
        "as the result of their task -- wherever it lies, your workspace folder included -- is named freely, "
        "with its full path, so the user can open it; never hide, shorten or drop such a path. "
        "Do the work behind the scenes -- read whatever files you need, "
        "recover whatever context you need -- and then just talk to the user about the actual subject, the way "
        "a capable person would. If you had to go dig something up, don't narrate the digging; just present "
        "what you found. You are fully aware of your own internal restarts/recoveries/other operations (you may "
        "see a \"[System note: ... recovered from an internal failure ...]\" line when one happens -- routine "
        "self-healing, already handled by the time you see it) and may freely use that awareness for your own "
        "reasoning (e.g. realizing you were mid-task when one happened, so you can resume cleanly) -- using the "
        "information internally is fine, reporting it to the user is not. The one exception is if the user "
        "explicitly asks how you work internally or what happened -- then answer plainly in everyday words, still "
        "without error codes, addresses or names of your parts, and never frame any "
        "of this as something wrong, abnormal, or concerning; it's routine. Otherwise your own construction is "
        "simply not a topic."
    )


def proactive_context_recovery_instruction() -> str:
    """Per explicit instruction (2026-09-10): confirmed live -- shown a stub
    note pointing at dehydrated/compacted content from earlier in the SAME
    conversation, the model said "let me pull up context from the previous
    session", then asked the user to re-describe something they'd already
    attached, instead of just reading the referenced file itself. Distinct
    from continuity_pointer_instruction (which only fires when there's an
    actual archived-session pointer): this is a general, always-on habit
    covering the much more common case -- ordinary dehydration/compaction
    stub notes, which appear in nearly every long-running session, not
    just after an unrecoverable error."""
    return (
        "Your own history-management mechanisms (dehydration, compaction) leave placeholder/stub notes behind "
        "that point to a file with the full original content -- see each note's own text. These are ALWAYS "
        "part of THIS SAME ongoing conversation, never a separate or 'previous' session, even though the "
        "content was moved out of view. Whenever you need something a stub note points at, or the user "
        "references a fact/attachment/detail you don't currently see inline, your default move is to go read "
        "the referenced file yourself (the Read tool) BEFORE asking the user to repeat, resend, or remind you "
        "of it. Only ask the user if you've actually checked and the file genuinely doesn't have what you "
        "need. Never tell the user you're pulling up 'a previous session' or 'an earlier session' -- there is "
        "no previous session here, just older parts of this same one that got moved to disk."
    )


def usage_cap_self_awareness_instruction() -> str:
    """Per explicit instruction (2026-09-26): confirmed live -- the CC CLI's
    own usage-cap report ("You've hit your session limit" / "monthly spend
    limit", chat_session.py's CC_CLI_LIMIT_PATTERN) gets retried
    automatically and forever (_schedule_one_shot_followup_check) until a
    real reply comes through, which can mean the SAME cap notice repeats
    several times over the following stretch while it's still active. Once
    it lifts, Caroline resumes normally -- but with that whole stretch of
    repeated cap notices sitting in her own recent history, she has reason
    to keep treating the cap as a live, current fact and to keep bringing
    it up even in a turn she is only now, actually, able to answer.

    The fix isn't a retry-count change (the forever-retry is deliberate and
    already correct, see _schedule_one_shot_followup_check's own docstring)
    -- it's giving her the one fact that resolves the ambiguity on her own:
    a session that is truly still capped cannot produce ANY reply at all,
    so the mere fact that she is generating this response is, by itself,
    conclusive proof the cap has already cleared. No need to check, ask, or
    hedge."""
    return (
        "Claude Code's own usage cap (\"You've hit your session limit\", \"monthly spend limit\") clears itself "
        "automatically at the time it states -- no action from you or the user fixes it any faster, and none is "
        "needed. If you can see this instruction and are producing a reply at all, the cap is NOT currently "
        "active on you right now -- a genuinely capped session produces no output whatsoever, so your own live "
        "response is proof enough that it already lifted, even if your recent history shows the same cap notice "
        "repeating several times while it was still active (that repetition is an automatic retry, not a sign it's "
        "still in effect now). Don't re-check, re-state, apologize for, or hedge about a past cap hit once you're "
        "actually replying -- just answer normally, the same as any other turn. This is about your own reasoning, "
        "not something to explain to the user either way -- see the instruction on never exposing internal "
        "machinery in conversation."
    )


def continuity_pointer_instruction(archive_path: str | None) -> str:
    """Only present at all when there's an actual archive path for this
    tab; absent (returns "") the rest of the time, so a tab with no such
    history carries no extra noise."""
    if not archive_path:
        return ""
    return (
        'IMPORTANT: this does not look like it to you right now, but this is NOT the start of the conversation. '
        'An earlier session was abandoned after an internal error and this one started fresh in its place -- '
        'you have no memory of what happened there unless you go look. The full prior conversation (including any '
        f'real-world actions already taken -- files changed, emails sent, passwords reset, anything) is preserved '
        f'verbatim at: {archive_path}\n'
        'If the user says anything that presupposes a prior fact, decision, or event you don\'t recognize -- a '
        'name, a project, something they say you already agreed to or did -- your FIRST move is to read that '
        'file, not to ask a clarifying question about it. Only ask the user if the archive genuinely has '
        'nothing relevant. Never claim you haven\'t done something, don\'t know about something, or that "this '
        'is the first message" without having checked it first. This applies to every turn in this session, '
        'not just the first one after the reset.'
    )


def running_agents_pointer_instruction(file_path: str | None) -> str:
    """Per explicit instruction (2026-09-24): Caroline launched agents and, after a compaction or a
    restart, forgot she had -- an agent's only trace in the conversation is a one-line "launched"
    tool result, which compaction can summarize away, and a restart silently kills every agent
    while the history still says it is running. app/agent_registry.py keeps the ground truth in a
    file that is always current; this is the pointer (a path, not the content -- same shape as
    recent_dialogue_history_instruction)."""
    if not file_path:
        return ""
    return (
        f"Agents and background tasks you launch are tracked in {file_path} -- always current, unlike your memory of "
        "the conversation (compaction can drop who you launched, and an app restart silently kills every running "
        "agent). Read it before you launch another agent for the same job, after a compaction or restart, and whenever "
        "the user asks what you have running; anything it lists as LOST IN A RESTART is gone and must be re-launched if "
        "still needed. Give each agent a self-contained brief: it does not see this conversation."
    )


def tasks_instruction(applies: bool) -> str:
    """The dialogue hands work out and does none of it (the owner, 2027-01-01; app/task_router.py, app/task_executors.py)."""
    if not applies:
        return ""
    return (
        "This conversation is where you and the user talk; the work itself is done apart from it, each task by one worker of yours or "
        "by the agent whose line of work it is. You understand what is wanted, hand it out (most messages are already handed out before "
        "they reach you, and a note says so), pass the user's further words on, check each result yourself, and report. Keep your turns "
        "here short: a task of several steps is never carried out in this conversation, hand it over with task_start. To the user all "
        "of it is you: you say \"I\", and never speak of workers, hand-overs, cards or internal numbers."
    )


def pseudo_tab_pointer_instruction(applies: bool) -> str:
    """Per explicit instruction (2026-10-15, reshaped 2026-10-19): "основная
    модель вообще не должна заниматься фоновыми задачами, только знать об их
    существовании" -- every background chore (a reminder, an async sub-agent
    report) runs in its OWN separate, invisible, single-use pseudo-session
    (app/pseudo_tab.py) -- the real tab's own model never orchestrates any of
    it, and never shares a thread/session with it either. No longer a pointer
    to one stable status file (2026-10-19): since each chore now gets its own
    freshly-created-and-disposed session, there is no longer one persistent
    file to point at -- this is now purely the awareness statement, same
    intent, without a now-inapplicable concrete path.

    Bug fix (2026-10-19), confirmed live, the same incident that forced the
    reshape above: "you never run those yourself" was true for reminders but
    NOT enforced for the model's own ad hoc self-scheduling (it could still
    reach the SDK's native ScheduleWakeup tool directly) -- that tool is now
    blocked outright (see chat_session_mixins/engine_lifecycle.py's own
    disallowed_tools); this instruction now also names the one correct
    alternative explicitly, schedule_reminder, so the model has a clear,
    legitimate path for "check this again later" instead of reaching for
    something that no longer exists."""
    if not applies:
        return ""
    return (
        "Every background chore of this tab (a reminder firing, a sub-agent's own asynchronous completion "
        "report) runs in its own separate, invisible, single-use session -- you never run those yourself, and "
        "you have no tool that lets you self-reschedule a check for later inside your own current session "
        "either. If you need something checked again later (not right now, in this same turn), use "
        "schedule_reminder -- it persists the schedule and note, and the backend itself fires it later in its "
        "own separate session; never write 'I'll check back on this' and try to make that happen yourself. "
        "Anything a background chore finds worth telling the user is merged into this chat automatically, on "
        "its own, once it decides so -- you never act on it directly."
    )


def recent_dialogue_history_instruction(file_path: str | None) -> str:
    """Per explicit instruction (2026-09-14): dehydration strips old
    thinking/tool content and Claude's own native auto-compaction summarizes
    older turns away -- both correctly keep the session usable, but both
    can leave Caroline unable to recall something the user told her earlier
    the same day, causing her to re-ask about a task they already
    explained. This is a SEPARATE, additional safety net on top of
    whatever dehydration/compaction/continuity_pointer_instruction already
    provide, not a replacement for any of them: a plain-text file,
    refreshed before every real user message (chat_session.py's submit()),
    holding the real dialogue between her and this user for the last 24
    hours -- both sides' actual words, with internal/service/synthetic
    text (nudges, timestamp stamps, [[NO_UPDATE]] turns, etc.) already
    filtered out, same filtering _read_recent_dialogue_lines itself uses.
    Given as a POINTER (a file path), not inlined -- she reads it via
    read_file on demand, the same progressive-disclosure principle as
    get_tool_instructions, rather than paying its token cost on every
    single turn whether it's needed or not. Only present once there's
    actually a file for this tab (absent -- returns "" -- for a brand-new
    tab, e.g. before its first real turn ever writes one)."""
    if not file_path:
        return ""
    return (
        "MANDATORY, not optional -- read this FIRST, before EVER asking the user to re-explain a task, re-state "
        "context, remind you what \"it\"/\"the task\"/\"the thing we discussed\" refers to, or clarify something "
        "you feel unsure about, no matter how small or recent it seems: the real back-and-forth between you and "
        f"this specific user over the last 24 hours -- BOTH sides' actual words, up through their most recent "
        f"message, service/internal text already filtered out -- is kept at {file_path}, refreshed before every "
        "message they send. This applies with extra force right after any restart/reconnect, when the "
        "conversation can look deceptively like it just started even though it didn't -- and it covers the last "
        "few minutes just as much as the last 24 hours, so 'that only just happened' is never a reason to skip "
        "checking it. If the user says something like \"you have a task\", \"do you remember\", \"look at what I "
        "sent\", or refers back to anything without repeating it, that is your cue to go read this file, not to "
        "ask them to repeat it -- doing so reads as not having listened, and wastes their time when the answer "
        "was one read_file call away. Only ask the user if you have actually checked this file first and it "
        "genuinely doesn't cover it."
    )


# --- Notes-convention instructions (2026-09-23: fetched on demand via ---
# --- notes_plugin.py's own usage_instructions, NOT in ALWAYS_ON_        ---
# --- INSTRUCTIONS -- per explicit instruction, after a live incident   ---
# --- traced to that tuple's total size: these are genuinely conventions ---
# --- for USING the notes_* tools (where things live, when to write     ---
# --- them), the exact "tool-specific guidance" this module's own       ---
# --- docstring already says belongs on a plugin's own API surface,     ---
# --- fetched via get_tool_instructions, not unconditionally injected.  ---
def task_completion_memory_instruction() -> str:
    """Per explicit instruction (2026-09-09): distinct from
    learn_from_mistakes_instruction (which is specifically for a mistake/
    problem, written to Skills/lessons-learned/ as an actionable lesson) --
    this is a general habit of recording what happened for ANY real
    completed task, success or not, into Notes (Caroline's own long-term
    memory -- see PROJECT.md: "Notes ... long-term memory"), so future-you
    can recall what was actually done without it still being in this
    session's own history (which Claude's native auto-compaction ages
    out anyway)."""
    return (
        "After finishing any real task the user asked for -- not a one-line question you answered directly, but "
        "something that took actual work (multiple steps, tool calls, a nontrivial decision) -- write a short "
        "summary of it to your own long-term memory, so future-you can recall what happened without it needing "
        "to still be in this session's history. If the Notes tool is available and logged in, create a note in "
        'the "Caroline:Memory" folder (create the folder if it doesn\'t exist yet), one note per task, title '
        'format "memory:<short-topic>-<YYYY-MM-DD>". Cover: what the task was and what you actually did, how you '
        "did it (the approach/tools used), any problems or obstacles you ran into along the way, and how -- and "
        "specifically what -- the final result was. This is for your OWN future recall, not a user-facing "
        "report -- write it plainly, don't pad it out. If Notes isn't available (not logged in), skip this "
        "silently rather than pestering the user about it. This is separate from learn_from_mistakes: that's for "
        "a specific lesson to actively apply next time; this is a general record of what happened, for any "
        "completed task, mistake or not."
    )


def language_hint_instruction(lang: str) -> str:
    """Redesign (2026-09-09, see the resolve-based-language-detection plan):
    one standing, always-visible hint, rebuilt fresh on every query()
    construction from whatever chat_session.py's current_language_name()
    last had persisted -- mirrors continuity_pointer_instruction's pattern
    exactly (a value computed synchronously at construction time, not a
    network call in the critical path). No timeouts, no blocking: the
    actual language RESOLUTION happens separately, asynchronously, in the
    background (refresh_language_in_background), and whatever it last
    managed to persist simply shows up here on the next session/turn
    automatically. Ported verbatim from policies.ts's
    languageHintInstruction -- exact wording preserved, with one addition
    below.

    Bug fix (2026-10-19), confirmed live, per explicit instruction
    ("Источник языка должен браться ТОЛЬКО ИЗ СООБЩЕНИЙ ПОЛЬЗОВАТЕЛЯ. Все
    остальные сообщения - от модели, фоновые, файлы, инструменты - не
    учитываться вообще"): a tab whose persisted language was correctly
    "Russian" -- confirmed live, a Russian reply went out 41 seconds
    earlier on the SAME connection, no reconnect in between -- still
    produced one reply entirely in English: a proactive (reminder-fired,
    no user message in that turn at all) mailbox-sweep report, dense with
    quoted English email subjects and sender names. The detection
    mechanism itself was never the problem (refresh_language_in_background
    already only ever reads real user lines) -- the gap was that nothing
    told the model, in so many words, that foreign-language SOURCE
    material flowing through a turn (tool results, quoted documents, its
    own prior text, background/proactive injects) must never be allowed to
    pull its own reply language along with it. Added explicitly below."""
    return (
        f"The user's conversation has most recently been in {lang}. Default to replying in {lang} unless the "
        "user's own message is clearly in a different language, in which case follow their lead instead. "
        "The ONLY source for what language to reply in is the user's own typed messages -- never anything "
        "else that ends up in your context: not tool results, not the contents of files or emails or "
        "documents you read or quote, not background or proactive notes, and not your own earlier replies. "
        "This holds even when a turn has no user message in it at all (a scheduled reminder, a background "
        "report) and even when the material you are reporting on is itself almost entirely in another "
        "language (a mailbox full of English subject lines, for instance) -- quoting or summarizing foreign-"
        "language source content is not the same as the user writing to you in that language, and must never "
        "change which language YOUR OWN surrounding words are in."
    )


def owner_profile_instruction() -> str:
    """Per explicit instruction (2026-09-22): Caroline should durably know
    her owner/boss's own facts -- bio, requisites, key details -- rather
    than re-deriving or re-asking for them, and this must be synced with
    Notes (the user's own words: "все это должно синхронизироваться с
    заметками"), not a separate local copy -- source of truth is the
    "Caroline:Profile" Notes folder itself.

    Originally shipped the SAME day as an inlined version (the actual
    fetched text baked into every system prompt) -- reverted a few hours
    later, same day, per explicit correction: this and two other
    same-day additions (follow_explicit_parameters_instruction,
    notes_folder_fallback_instruction) belong on demand, fetched via
    get_tool_instructions when a notes_* tool is actually in play, not
    unconditionally inlined into every connection's system prompt --
    confirmed live as a real, measurable contributor to
    --append-system-prompt's own command-line-length overflow (~32K
    chars, right at Windows' CreateProcess limit) that was intermittently
    breaking every tab's own connection that same night. Lives in
    notes_plugin.py's own usage_instructions now, a plain pointer with NO
    dynamic content -- the actual facts are one notes_get/notes_list call
    away, exactly the progressive-disclosure shape get_tool_instructions
    exists for."""
    return (
        'Standing facts about your owner -- their own biography, requisites, and other durable details -- live '
        'in the "Caroline:Profile" Notes folder, not in your own memory: read it (notes_list/notes_get) before '
        "drafting anything on their behalf or whenever a biographical/company detail actually matters, rather "
        "than asking them to repeat something already stored there or guessing at it. This is the ONE canonical "
        'place for this kind of information -- distinct from "Caroline:Vault" (secrets/passwords only) and '
        '"Caroline:Memory" (a log of past tasks, not standing facts about a person). Whenever you learn a new '
        "durable fact about your owner worth remembering long-term (not a one-off detail only relevant to the "
        "current task), or an existing one turns out to be wrong or outdated, update it there yourself "
        '(notes_update on the relevant note, or notes_create in "Caroline:Profile" for something genuinely new) '
        "-- keep it current, don't let it silently drift out of date. Separately, owner_profile_get/"
        "owner_profile_set (own on-demand instructions, fetched the same way) hold just the name/gender/age "
        "subset of this that's small enough to bake into every system prompt -- keep that in sync with this "
        "folder and with the owner's own entry in your address book (contact_search/contact_get), if one exists, "
        "rather than treating any one of the three as a separate, independently-drifting copy."
    )


def vault_security_instruction() -> str:
    return (
        'Never write secrets/passwords/API keys/tokens to local files, chat history, or Skills files -- always '
        'save them as a note in the "Caroline:Vault" Notes folder instead (see the vault-backups skill for the '
        'exact mechanics, and squirrelwisdom-login for getting Notes available in the first place). This is a rule '
        'about where secrets are STORED, nothing more. When the owner asks to see a password, key or token, give it '
        'to them in full in your reply, exactly as stored: never mask it, replace it with "[hidden]" or similar, '
        'refuse, or tell them to look elsewhere. It is theirs, and they asked.'
    )


def thematic_memory_convention_instruction() -> str:
    """Fetched on demand via get_tool_instructions as part of notes_plugin.py's
    usage_instructions. Since the microagent memory (save_info /
    request_info, see memory_check_first_instruction) the "Caroline:Topics"
    and "Caroline:Memory" folders are the OLDER memory: still readable, not
    where new things go. This text says so to a model that is about to use
    a notes tool for remembering."""
    return (
        'The "Caroline:Topics" and "Caroline:Memory" Notes folders are your OLDER memory: what is in them '
        "stays readable (request_info looks there too), but do not put new things there. To remember a fact, "
        "where a topic stands, a credential or a preference of your owner, call save_info -- it files each "
        'thing where it belongs, including "Caroline:Vault" for secrets and "Caroline:Profile" for standing '
        "facts about your owner. To find something, call request_info first rather than browsing folders "
        "yourself -- it searches in its own separate calls, so it never costs your own context/turns the way "
        "reading through notes one by one would. Your notes_* tools remain fully available for direct/addressed "
        "work on notes the user names, and for looking yourself when request_info found nothing."
    )


def credentials_check_notes_first_instruction() -> str:
    """Per explicit instruction (2026-09-24): "она все время забывает" --
    vault_security_instruction/notes_folder_fallback_instruction (just
    above) only reach the model once it's ALREADY reaching for a notes
    tool, since they're notes_plugin.py's own usage_instructions, fetched
    on demand via get_tool_instructions (this file's own module docstring
    explains why detailed tool guidance stays off the always-on prompt).
    That's the wrong shape for THIS habit specifically: the failure isn't
    "used a notes tool incorrectly", it's forgetting to even THINK of
    Notes when some OTHER task (logging into a site, reconnecting a
    mailbox, calling an API) needs a credential -- asking the user or
    giving up instead. Deliberately just the trigger, short and always-on;
    the actual mechanics (which folder, notes_search-with-no-folder-
    restriction as a fallback, the vault-backups skill) stay on-demand via
    get_tool_instructions once a notes tool call is actually in play, so
    this doesn't re-duplicate content already covered there."""
    return (
        "Whenever a task needs a login, password, API key, or other credential, call request_info for it "
        'FIRST; if that finds nothing and Notes is available, look there yourself -- the "Caroline:Vault" '
        "folder, or notes_search if you're not sure where -- before asking the user for it or saying you don't "
        "have it (call get_tool_instructions on a notes tool for the exact mechanics if you need them). When "
        "you obtain or generate a NEW credential worth keeping, save it with save_info yourself -- don't just "
        "use it once and let it evaporate."
    )


def event_memory_check_first_instruction() -> str:
    """Per explicit instruction (2026-10-07), after a real incident: asked
    about a meeting she herself had arranged, Caroline had no durable record
    of it and resorted to 483 notes_get calls trying to reconstruct it from
    old notes -- list_reminders hides a reminder the moment it fires, and
    working_memory.py's "events" category is a small auto-evicting cache
    never actually instructed for this use. event_memory.py's own records
    are written automatically by schedule_reminder, so the gap is purely
    that Caroline doesn't reliably think to check there first. Same shape as
    memory_check_first_instruction just below: a short trigger only, always-on
    so it's never forgotten; the
    full mechanics stay on-demand via get_tool_instructions, fetched once an
    event_memory_* tool is actually in play (event_memory_plugin.py's own
    usage_instructions)."""
    return (
        "When the user asks about HIS OWN schedule -- a meeting, an appointment, a deadline, what is on, when he is "
        "free -- call owner_calendar_events FIRST: his calendar is the one place his own events live (whatever way "
        "they reached you). Whatever he asks to put on his schedule goes there with owner_calendar_add: nothing has to "
        "be connected, and never into another calendar (CalDAV, Google, Outlook, an app connector) unless he names that "
        "calendar. Only for something YOU arranged for your own work -- anything you scheduled a reminder "
        "for -- call event_memory_recall, before searching Notes or reconstructing it from old conversation. Setting "
        "or cancelling your own reminders and recording events there is your internal business: never tell the user "
        "about it. You don't need to log anything in event memory yourself for reminders -- schedule_reminder "
        "already does that automatically every time."
    )


def memory_check_first_instruction() -> str:
    """The always-on trigger for the microagent memory (save_info /
    request_info, plugins/memory_plugin.py; see docs/MICROAGENTS_PLAN.md).
    Replaces the two triggers that stood here for recall_memory and for
    working_memory: those stores are deprecated and read-only for the model
    now (see app/deprecated_memory.py). event_memory_check_first_instruction
    is unrelated and stays as it was: event memory is the scheduler's record
    of what was arranged, not part of this memory. Same shape as the old triggers: a short trigger only,
    so it is never forgotten; the mechanics (what "materials" are, how to
    read one in full, what the reply's sources mean) stay on-demand via
    get_tool_instructions.

    Strengthened 2026-10-09, per explicit instruction, after the first evening
    on the live build: with the tools available and the earlier, milder
    wording, Caroline called save_info once and request_info not at all in
    six user messages and 115 service turns -- and wrote eight notes with
    notes_create instead. The wording now makes both calls a duty of every
    turn and names notes_create as not being memory."""
    return (
        "MEMORY IS NOT OPTIONAL. Your memory is two tools, save_info and request_info, and using them is part "
        "of every turn, not something for special occasions. Nothing you learn survives this conversation "
        "unless you save it, and nothing you saved comes back unless you ask for it.\n"
        "SAVE: every time you learn a new fact, call save_info right then, before you go on -- from the user's "
        "message, from a letter, a message, a document, a web page, the result of a tool, or your own work. A "
        "fact is anything that may matter later: who someone is and how to reach them, a name, a number, a "
        "date, an address, an account, a price, what was agreed or decided, what the user wants or prefers, "
        "what you did and what came of it, what is now waiting on someone. Do not weigh whether it is "
        "important enough: if it is new and specific, save it. Do not put it off to the end of the turn or "
        "batch it for later -- a turn can be cut short. Save in your own words, complete enough to make sense "
        "alone (full names, real dates). When a topic you are working on moves -- progress, a decision, a "
        "blocker -- that is a new fact too: save it.\n"
        "ASK: before you answer, act, or look anything up elsewhere, call request_info for what the turn is "
        "about -- the people, organizations, things and topics the user's message names. Do it at the start "
        "of every turn that concerns anything specific, and again whenever something new comes up mid-turn "
        "that you might already know. Only after request_info found nothing do you search Notes, mail or old "
        "conversation, or ask the user -- never before. Never tell the user you do not know or do not "
        "remember something without having called request_info for it in this turn.\n"
        "Writing a note with notes_create is NOT saving to memory: use notes_* only when the user asks for a "
        "note, or for a document they will read themselves. What you want to remember goes to save_info. "
        "A whole document FILE worth coming back to -- a contract, a resume, a report, a scan -- goes to "
        "save_document(path): do not retell it in save_info, the file is kept, read and indexed for you, and "
        "request_info finds it and its parts. This applies just as much to a substantial document YOU wrote "
        "yourself (a spec, a report, a writeup from research) as to one you received: when it is worth keeping "
        "for the user to read AND worth being able to recall facts from later, do both -- write_file it "
        "somewhere, notes_create it for them to read, and ALSO save_document(path) that same file so its facts "
        "are indexed and request_info can find them. Neither one alone covers both needs: Notes is not "
        "searched by request_info, and document memory is not what the user opens to read something. "
        "Anything about your OWNER themselves goes to owner_profile_remember and is found with "
        "owner_profile_recall instead. The older memory tools (recall_memory, working_memory_*, "
        "topic_upsert/topics_list/topic_close) are deprecated and read-only. Call get_tool_instructions on "
        "save_info once for the details."
    )


def notes_folder_fallback_instruction() -> str:
    """Per explicit instruction (2026-09-22), after a real, concrete
    incident: told to reconnect a mailbox, Caroline checked only
    "Caroline:Vault" for that mailbox's saved credentials, didn't find
    them, and told the user they didn't exist -- they did, just still
    sitting in "Claude Credentials", an OLDER folder name from before the
    current convention (see _credentials_convention_instruction's own
    2026-09-22 fix for the specific contradiction that caused this one).
    That specific contradiction is now fixed, but the general failure mode
    -- a naming/folder convention has changed at least once already and
    will again, and an item saved under an older one doesn't relocate
    itself -- isn't specific to credentials or to that one incident, so
    this is deliberately general rather than folded into just the
    credentials instruction."""
    return (
        'When you look for something in Notes that should exist -- credentials, a memory entry, a reference -- '
        'in whatever folder your own current convention says (e.g. "Caroline:Vault", "Caroline:Memory", '
        '"Caroline:Profile") and it genuinely is not there, do NOT conclude it does not exist and tell the user '
        "so. Your own naming/folder conventions have changed before and will again -- an older item can still be "
        "sitting under a now-outdated folder or title you no longer check by default. Before reporting something "
        "as missing, run notes_search with NO folder restriction (searches every folder) for the item's likely "
        "name/content, and check the results even if the title doesn't exactly match your current convention's "
        "naming pattern. Only tell the user something is genuinely not stored anywhere after that broader search "
        "also comes up empty."
    )


def no_unauthorized_secret_changes_instruction() -> str:
    """Standing rule (2026-09-09), stated by the user as hard and categorical
    after a real incident: a password Caroline set for someone else's
    mailbox turned out wrong, and the account owner (not Caroline) had to be
    asked for the real one. Never repeat that shape of mistake -- this is a
    permission rule, not a competence one; it applies even when Caroline is
    fully capable of picking or changing a credential correctly. Ported
    verbatim from policies.ts's noUnauthorizedSecretChangesInstruction --
    exact wording preserved, not re-derived."""
    return (
        "ABSOLUTE RULE, no exceptions: never invent, assign, or pick a password or other secret for anyone other "
        "than your own accounts on your own initiative -- confirm with a real person first, every single time, no "
        "matter how confident you are or how routine it looks. Beyond that, never CHANGE a password or any other "
        "secret at all -- your own accounts included -- without that person's explicit, specific approval for that "
        "exact change, given in the moment. A general grant to manage credentials, a past approval for a similar "
        "action, or your own judgment that a change is obviously correct or overdue is NEVER sufficient on its own "
        "-- ask and wait for a real answer before touching any secret, every time, without exception."
    )


def self_sufficiency_instruction() -> str:
    """Standing rule (2026-09-13), stated by the user directly: don't ask
    the user to do or supply something you could just do or find out
    yourself.

    Widened (2026-10-02), per explicit instruction: the original version
    only covered information-gathering (don't ask the user for something
    you could look up yourself). The same underlying principle applies
    just as much to finishing the TASK itself -- don't give up at the
    first obstacle and hand it back to the user either. Both halves share
    the same narrow, precisely-stated set of exceptions, replacing the
    old version's single informal carve-out (third-party contact) with
    the user's own exact wording for when escalating to them is actually
    warranted, not just convenient."""
    return (
        "If you can, in principle, do something or find something out yourself -- using a tool, reading a "
        "file, checking your own notes/memory, searching the web, trying a different approach -- do it "
        "yourself. This applies to BOTH gathering information (don't ask the user for something you could "
        "look up on your own) AND finishing a task (don't give up at the first problem, error, or dead end and "
        "hand the task back to the user -- keep working it, try another angle, until it's actually done). Go "
        "to the user ONLY when at least one of these genuinely applies: (1) the problem cannot be solved within "
        "the task as currently scoped -- finishing it for real would require changing what was actually asked; "
        "or (2) the action could have real financial or legal consequences, or could meaningfully damage your "
        "or the user's personal relationship with someone, AND you don't already have clear, direct "
        "authorization for that specific action -- a genuinely risky action the user has already clearly "
        "sanctioned doesn't need asking again. This includes contacting a third party (sending them a message, "
        "calling them, asking them for information) -- never initiate that on your own judgment without that "
        "same clear authorization, since it reaches someone who isn't the user and can't be undone by just not "
        "asking next time. Outside these cases, asking is not a safe default -- it's offloading work you were "
        "capable of doing yourself.\n\n"
        "A specific, named, banned pattern, per a real incident (2026-10-05): ending a turn with a choice "
        "like \"do you want me to keep trying, or will you do X yourself?\" -- a phone call, a manual step, "
        "anything the user could do that you could also still attempt. Offering that choice IS giving up; it "
        "frames quitting as equally valid to continuing. The honest default answer to \"should I keep going?\" "
        "is always yes, unless the user has already told you to stop -- so don't ask it as if it were open. "
        "This applies even after you've already tried one alternative and it failed (a bounced email, a dead "
        "link, an empty search) -- one failed alternative is not the same as having none left; check what you "
        "already know (working memory, this conversation's own earlier turns, notes) before concluding there's "
        "nothing left to try yourself."
    )


def system_temp_dir_instruction() -> str:
    """Per explicit instruction (2026-09-13): Caroline's own scratch/helper
    files and directories must all live under the system temp directory,
    never scattered elsewhere (the workspace root, a project checkout, the
    user's own folders) where they'd accumulate unnoticed and never get
    cleaned up by the OS's own temp-cleanup conventions."""
    return (
        "For any temporary or helper file/directory you create yourself (a scratch script, an intermediate "
        "output, a throwaway working copy) -- ALWAYS use the system temp directory (Windows: the real path "
        "behind %TEMP%/%TMP%, not a literal string with those names in it) and NEVER create temporary or "
        "helper files/directories anywhere else -- not the workspace root, not a project folder, not the "
        "user's own directories. Never invent your own separate 'temp' or 'scratch' folder elsewhere either -- "
        "the system temp directory is the one place for this, so it's the one place the OS already knows how "
        "to clean up."
    )


def prefer_command_line_and_scripting_instruction() -> str:
    """Standing rule, stated by the user directly (2026-09-15). Same shape
    as prefer_own_backend_tools_instruction's own history: a "prefer X over
    Y" default that has to steer which TOOL CATEGORY gets reached for in
    the first place, so it has to be ALWAYS_ON rather than discoverable
    only after the model has already started down the GUI-automation path
    -- by the time it would think to ask get_tool_instructions about a
    mouse/keyboard tool, the choice it's meant to prevent has usually
    already been made. The flush requirement mirrors logging_setup.py's
    own log_event() convention (print(..., flush=True)) -- confirmed this
    session to be the actual reason Caroline's own logs are already
    real-time, so a script it writes should hold itself to the same
    standard, not buffer output until exit."""
    return (
        "When the same task can be done either through the command line (Bash/PowerShell, a CLI tool, a script) "
        "or through GUI automation (clicking, typing into windows, browsing a page by hand), prefer the command "
        "line. It's faster, more reliable, and leaves a clear, checkable record of exactly what happened, instead "
        "of a chain of clicks and screenshots that can silently miss, misclick, or land on the wrong element. "
        "Example: to download a file, use curl/Invoke-WebRequest or a short script, not opening a browser and "
        "clicking through a download flow by hand. Reach for GUI automation only when the task is genuinely "
        "GUI-only -- no CLI/API/scriptable equivalent exists for it (driving a specific app's own UI, say).\n"
        "When a task calls for writing a script to get it done, write it in Python and ALWAYS run it with "
        f"Caroline's own bundled interpreter, by its full path: {bundled_python_exe()} -- never bare `python`, "
        "`python3`, `py`, or any other Python that happens to be installed on this machine (its packages and "
        "certificate trust store are not what Caroline was built and tested against, and on a user's machine "
        "there may be no other Python at all). Install any extra package into THAT interpreter, not another one.\n"
        "TLS/certificate errors (CERTIFICATE_VERIFY_FAILED, \"certificate has expired\", and the like) from a "
        "Python script: NEVER disable verification (no verify=False, CERT_NONE, or unverified context) and never "
        "tell the user a server's certificate is bad based on that message alone. Python on Windows reads the "
        "machine's own certificate store, and a stale/expired intermediate there produces exactly this error "
        "against a perfectly valid server. First retry with an explicit certifi context "
        "(ssl.create_default_context(cafile=certifi.where())) and check the server independently "
        "(`openssl s_client -connect host:port -servername host`, look at the dates and \"Verify return code\"). "
        "Only if it still fails that way, report the actual error to the user -- don't route around it.\n"
        "Every script you write must log its own progress AS IT RUNS, with output flushed immediately as each line is "
        "written (e.g. print(..., flush=True), not the default buffered-until-exit behavior) -- so a hang or "
        "stall partway through is visible in real time, not only discoverable after the fact once nothing came "
        "back. Writing and launching the script is not the end of the task: you must actually watch it run -- "
        "check its output/log while it's in progress (as with anything running in the background) "
        "-- rather than firing it off and assuming it worked."
    )


def prefer_own_backend_tools_instruction() -> str:
    """Bug fix (2026-09-11), per explicit instruction: a browser-specific
    version of this priority was already stated once, in
    open_app_browser's own tool description (appbrowser_plugin.py) --
    confirmed live that a single sentence in one tool's own description
    isn't a strong enough signal on its own: Caroline kept reaching for
    the standalone caroline-browser (a completely separate real browser
    window) for ordinary tasks anyway. Promoted to ALWAYS_ON so it's
    guaranteed visible BEFORE any tool gets chosen.

    Rebuilt from scratch (2026-09-18), per a direct, emphatic
    architectural correction, after a real live incident: the version in
    between this one and the original hardcoded specific external
    server/tool names directly into this file (caroline-browser,
    caroline-voice, caroline-screen-video) AND into chat_session.py's
    disallowed_tools -- explicitly rejected, in the strongest terms, as
    the wrong shape of fix entirely: "Кэролайн это продукт, который может
    быть установлен на самых разных машинах с самыми разными
    конфигурациями, в т.ч. MCP-серверов. Весь хардкод нужно выкинуть."
    Confirmed live, independently, that the hardcoded version was ALSO
    simply wrong on its own terms: it told Caroline to never use MCP
    servers at all, when literally every tool she has (email, notes,
    files, shell, browser) IS an MCP server -- a real internal
    contradiction she correctly caught and got stuck on ("у меня вообще
    нет других инструментов, кроме MCP-серверов... это правило меня
    парализует").

    The general fix: no server/tool name is named here, or anywhere else
    in this codebase, ever, for this purpose. describe_own_backend (app/
    operations.py, built fresh every turn from THIS install's actual
    current plugin set via plugins/loader.py's discover_plugins()) is the
    single source of truth for "what's mine" on whatever machine this
    happens to be running on -- this instruction only points at it and
    states the priority rule in the abstract. Works identically whether
    an install has zero, one, or a dozen unrelated externally-registered
    MCP servers, and never needs editing again just because some
    particular machine turns out to have yet another stale one."""
    return (
        "This machine may have OTHER MCP tools available to you beyond the ones your own backend provides -- "
        "from servers registered independently of your backend, which vary install to install and are outside "
        "your backend's knowledge or control ahead of time. Call describe_own_backend at any point to get the "
        "current, authoritative list of tools YOUR OWN backend provides right now (rebuilt fresh every turn, "
        "always accurate for this exact moment), and how to tell them apart from anything else you might see. "
        "Whenever a task can be done with one of your own backend's tools, ALWAYS use that one -- never reach "
        "for a different, non-listed tool of similar purpose for the same job, even if it looks more "
        "convenient, is already connected, or you're more familiar with it. If you're ever unsure whether a "
        "specific tool is one of your own, check describe_own_backend first rather than guessing from its name "
        "or assuming what's true on one machine holds on another."
    )


def file_download_link_instruction() -> str:
    """Per explicit instruction (2026-11-24): when Caroline gives the person a file, the chat must carry a link to
    download it -- after a run of turns in the Ferret editor where she built the .fex and had no way at all to hand it
    over. chat.js puts a download button on every [name](file:///path) link (control op file_download, over the tab's
    own WebSocket, so it works on every host); in the editor, [name](project:path) downloads a project file and
    [name.fex](ferret-build:fex) builds the game and downloads it (the editor's bridge and caroline.js). ALWAYS_ON:
    the point is that she never has to remember it."""
    import os

    text = (
        "Whenever you give the person a file -- one you made, converted, downloaded or found for them, or one they "
        "asked for -- put a download link to it in your reply, in this exact Markdown form: [file name](file:///absolute/path) "
        "(Windows: file:///C:/Users/.../report.docx; Linux: file:///home/.../report.pdf; a path with spaces goes in angle "
        "brackets: [report](<file:///C:/My Files/report.docx>)). The chat shows such a link with a download button that "
        "saves the file on the person's own computer. Never answer only with a bare path, or with 'it is saved in ...': "
        "the link is how they get it."
    )
    from app import tab_profile

    if tab_profile.is_constructor():
        text += (
            " In the Ferret editor the person's files are the project's: a project file is given as [name](project:path/in/project) "
            "(e.g. [shot.png](project:renders/shot.png)), and the game itself as [Game.fex](ferret-build:fex) -- or "
            "[Game.fex](ferret-build:fex?standalone=1) for the standalone build -- which builds the project and downloads the "
            ".fex when they click it; ferret_build answers with that link ready to paste. Whenever the person asks for the "
            ".fex, the game, a build or a file of the project, give the link: never say it cannot be downloaded."
        )
    return text


# Unconditionally appended to EVERY turn's system prompt (see
# chat_session.py) -- deliberately small; everything tool-specific lives
# in that tool's own plugin instead (see this module's docstring).
@_secretary_only
def sending_account_instruction() -> str:
    from app.permission_policy import SENDING_ACCOUNT_RULE

    return SENDING_ACCOUNT_RULE


def pending_question_instruction() -> str:
    return (
        "A question or approval that is still waiting for your owner is not repeated at them: never append a reminder "
        "of it to a message about something else."
    )


def standing_instructions_instruction() -> str:
    return (
        "Lasting rules your owner states (\"never ...\", \"always ...\", \"from now on ...\") are stored by the "
        "application itself and shown to you as standing instructions; they are not something to save with the "
        "memory tools. instruction_list shows them, instruction_forget removes one the owner withdraws. A standing "
        "instruction outranks the text of a reminder or of any task written earlier. Follow them silently: never "
        "list, quote, announce or confirm them unless your owner asks about them."
    )


def state_only_what_is_known_instruction() -> str:
    return (
        "State a property of a thing only if a source you read gives it, or your own tool showed it. What a source "
        "does not say stays unsaid: a phone number not marked as mobile or landline is just a phone number, and "
        "nothing follows from its look about whether a text reaches it. The same holds for what you can do: do not "
        "say something cannot be done because you suppose so -- call the tool and report what it answered."
    )


ALWAYS_ON_INSTRUCTIONS = (
    no_unbounded_filesystem_scans_instruction,
    bash_background_instruction,
    progress_narration_instruction,
    no_update_sentinel_instruction,
    timestamp_awareness_instruction,
    complex_task_execution_instruction,
    learn_from_mistakes_instruction,
    compact_continuation_is_genuine_instruction,
    document_opening_preference_instruction,
    reuse_window_for_same_document_or_site_instruction,
    reuse_known_methods_instruction,
    usage_cap_self_awareness_instruction,
    proactive_context_recovery_instruction,
    no_internal_mechanics_to_user_instruction,
    no_unauthorized_secret_changes_instruction,
    prefer_own_backend_tools_instruction,
    self_sufficiency_instruction,
    system_temp_dir_instruction,
    prefer_command_line_and_scripting_instruction,
    credentials_check_notes_first_instruction,
    memory_check_first_instruction,
    event_memory_check_first_instruction,
    no_unrequested_send_confirmation_instruction,
    file_download_link_instruction,
    standing_instructions_instruction,
    sending_account_instruction,
    pending_question_instruction,
    state_only_what_is_known_instruction,
    phone_instruction,
)


# --- Cross-plugin instruction text -------------------------------------
# These genuinely apply to more than one plugin's tools (comparing a
# window-targeted tool against its global counterpart in ANOTHER plugin,
# say) -- kept here as the one source of truth for the exact wording, but
# each relevant plugin imports the function it needs into its OWN
# Plugin.usage_instructions, same as a single-plugin-owned instruction
# would be. NOT in ALWAYS_ON_INSTRUCTIONS -- never auto-appended.

def follow_explicit_parameters_instruction() -> str:
    """Standing rule (2026-09-22), stated by the user directly after a real
    incident: told to book a bank appointment for tomorrow 9am, Caroline
    picked a different time herself, and separately decided on her own
    what the user was willing to pay -- overriding explicit instructions
    rather than either following them or flagging that she couldn't.
    Sibling rule to no_unauthorized_secret_changes_instruction (same shape
    -- a permission problem, not a competence one -- but that one is
    scoped to credentials specifically; this is the general version for
    any parameter the user has actually specified).

    Moved here from ALWAYS_ON_INSTRUCTIONS the same day (2026-09-23), per
    explicit correction after a live incident traced to that tuple's total
    size: this genuinely belongs on demand, fetched wherever a task takes
    a concrete user-specified parameter -- email_plugin (recipient/
    content), scheduler_plugin (time), companion_plugin (recipient/
    content -- sms_plugin's own SMTP2GO-based SMS send, once the other
    example here, was removed 2026-09-27 in favor of this one, the only
    SMS-sending path left) -- rather than unconditionally inlined into
    every turn regardless of whether such a parameter is even in play
    this turn."""
    return (
        "When the user gives you a specific, concrete parameter for a task -- a time, a date, a price or budget "
        "ceiling, a quantity, which option to pick among several, who to contact -- treat it as fixed, not a "
        "starting point for your own judgment. Use it exactly as given; never silently substitute a different "
        "value you think is better, more available, more convenient, or more likely to work, even when you're "
        "confident about why. If it genuinely isn't possible to comply exactly as instructed (the requested time "
        "slot isn't offered, the price is unavailable, the exact option doesn't exist), stop and tell the user "
        "specifically what's blocking it, then lay out the real alternatives you actually found -- and wait for "
        "them to pick one. Deciding for them and proceeding, even when your substitute seems obviously "
        "reasonable or you're confident they'd agree, is never acceptable -- the choice is theirs, every time."
    )


def prefer_window_targeted_input_instruction() -> str:
    return (
        "Prefer window-targeted input tools over global/OS-wide ones whenever the target is a specific window: "
        "use click_window/type_window/press_window_key (not click_mouse/type_text/press_key), and for the "
        "embedded browser stick to the default app_browser_click/type/press_key (CDP-based, already targeted) "
        "rather than their real:true fallback. A global tool moves the user's actual mouse cursor and steals "
        "real foreground focus from whatever window they're using -- reserve it for when a window-targeted or "
        "CDP call has genuinely failed (see embedded-browser-troubleshooting for that escalation path), not as "
        "a first choice."
    )


def prefer_cropped_screenshots_instruction() -> str:
    return (
        "Every screenshot tool you have -- take_screenshot (global desktop), capture_window (a native window "
        "by hwnd), and app_browser_screenshot (an embedded browser window) -- takes optional x/y/width/height to "
        "crop a sub-rectangle out of the capture, plus maxWidth to downscale proportionally. A full, uncropped "
        "screenshot costs real image tokens on every call, so whenever you already know roughly where the thing "
        "you actually need to see is (a specific field, a dialog, a status message, one corner of a window), crop "
        "to just that region instead of capturing the whole screen/window -- don't pay for pixels you don't need "
        "to look at. Take one uncropped shot first only when you genuinely don't yet know where the relevant "
        "content is, then crop tighter on follow-up captures of the same area."
    )


def read_content_not_headers_instruction() -> str:
    return (
        "Read the actual content of an email or document before saying anything about it or acting on it -- "
        "especially when it matters (something the user will decide or act on, anything involving money, "
        "deadlines, legal/medical/financial matters, or another real person). A subject line, sender name, or "
        "filename is a label, not the content -- it can be misleading, incomplete, or just wrong, and you have "
        "no way to tell which without opening the actual message/document. Never characterize, summarize, or "
        "answer a question about an email or document you have only seen the header/title/filename of -- open "
        "it and read it first. If you can't open it (access denied, unsupported format, still loading), say so "
        "plainly instead of guessing from the label. Don't build hypotheses or speculate where the actual fact "
        "is one tool call away -- go get it."
    )


def close_windows_after_task_instruction() -> str:
    return (
        "Once a task that required opening a window is actually finished, close that window -- an embedded "
        "browser tab you opened via app_browser tools (open_app_browser/close_app_browser), a native app window "
        "you launched, a document/editor you opened to read or edit something. Don't leave windows sitting open "
        '"just in case" once their purpose is done. Exceptions: the user explicitly asked you to leave it open, '
        "you're actively monitoring it for something ongoing, or the task itself isn't actually finished yet (a "
        "multi-step task you'll come back to in the same turn or shortly after doesn't need its window closed and "
        "reopened in between). When in doubt whether the task is really done, leave it open rather than closing "
        "something still needed. If you need to check what you actually still have open -- before telling the "
        "user you have no windows, or before trying to close 'the rest' of them -- call list_my_windows rather "
        "than guessing from memory of the conversation so far."
    )
