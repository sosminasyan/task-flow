---
name: tf-execute
description: Executing the plan in Task-Flow — handing out steps to executors by tickets, the model table and escalation, acceptance with checks, review, save points, end of phase. Load when the plan is ready or a task needs to be continued.
---

# Execution

## Before the first step
A medium or big task → `tf_save kind=pre-task message="point before task: <task>"`: saves anything unsaved, remembers the rollback point and orders a snapshot from the backup guard. For small tasks — an ordinary save point, without a snapshot.

## Loop over steps
1. `tf_next group=true` — the next step; neighbouring steps of the phase with other files may come along with it (they can be launched in parallel, one agent per step, in one message).
2. Does the step violate `RULES.md`? A question to the owner (`tf_inbox action=ask`), the task goes `waiting`, take the next independent step.
3. **Who does it:**
   - a few lines in a file that's already in your context, or a check step → do it yourself, mark it `tf_step status=done note="what was done and how it was checked"`;
   - everything else → an executor: `tf_dispatch role=executor step_id=…` → Agent with exactly the returned `subagent_type`, `model`, `effort`, `prompt` → the executor's report.
   - `tf_next` returned several steps → a separate `tf_dispatch` for each, then all Agent calls **in one message**.
   - **The agent went to the background** (the Agent call returned immediately, without a report) — this is normal in the app. Don't wait for it with calls and don't do its step yourself. Another independent step exists — launch it; none — end the turn with one line "executor of step … is working". The agent's report will arrive as a separate message: then acceptance (step 4) and right away the next step.
4. **Acceptance** (don't take the report at its word): `tf_check step_id=…` — runs the step's `check` command, plus file boundaries, syntax, presence of tests. Without a passed `tf_check`, `tf_result pass` won't be accepted; if it really can't be checked with a command, write in the note "check not possible: <reason>".
5. **Result:**
   - all clean → `tf_result ticket=… outcome=pass note="…"` (the step gets marked by itself);
   - a logical error (tests are red, did the wrong thing, went beyond boundaries) → `tf_result outcome=fail note="what exactly is wrong"` — the response immediately brings a ticket for the next rung with a ready `prompt`: launch it. Write the reason concretely: the next model and the analyst will see it;
   - **a temporary failure** (network, timeout, SSH, a locked file, API overload) is not a failure: wait and retry with the same ticket. Escalation is only for logical errors;
   - `tf_dispatch` returned `escalate` (the ladder is exhausted) → the architect (`role=architect`) works out what's wrong with the problem statement; if that doesn't help — a question to the owner and another step.
   - `tf_dispatch` refused with "split into steps" — the step has more than 5 files or no check: rewrite the plan (`tf_task action=plan`), steps of 1–5 files.
6. **Review as the ticket suggests** (`review` in the `tf_dispatch` response):
   - "immediately" (risk or a complex step — with any model, even Opus) → `tf_review` → `tf_dispatch role=reviewer`, in task — what to look at (the reviewer will read the diff itself);
   - "at end of phase" — accumulates until the end of the phase.
7. Save point after the step: `tf_save message="<task>: 1.2 — <what was done>"`.

## Don't loop
One failure — one rung up the ladder (Sonnet → Opus medium → Opus high → Opus xhigh), no retries on the same rung. Don't "fix after the executor" in your own context beyond a couple of lines: it's the most expensive way. If you disagree with the project's model table — `tf_route action=set_class cls=… model=… effort=… reason=…`.

## End of phase
`tf_result`/`tf_step` returned `phase_done: true`:
1. The "Check phase" step — run the check yourself: `tf_check cmd="…"`.
2. Phase review — always, whatever model did the work: `tf_review` → `tf_dispatch role=reviewer` → Agent → `tf_result` (pass — no remarks, fail — there are some). The reviewer found a defect in an accepted step → `tf_route action=blame step_id=… note="…"` and a new step to fix it (`tf_task action=add_steps`).
3. Only after the review: `tf_save kind=phase message="<task>: phase N done — <result>"` (the tool won't allow it earlier).
4. A short report in the chat: percentage, what works.

## End of a complex task
Before finishing — a wide review of the whole task: `tf_review since=<point before task>` → `tf_dispatch role=final_reviewer`. A full test run (`tf_check cmd=…`). Remarks → new steps, not "for later".

## Don't abandon the work
After each accepted step, take the next one right away (`tf_next`) — without a report to the owner and without the question "continue?". A report in the chat goes at the end of a phase and at the end of the task, and after it the work goes on if there is something to do. The turn ends only for the reasons from the section "When you may end the turn" of the main skill. Saving failed (`tf_save` returned an error) or a tool crashed — that's not a reason to stand still: record a lesson (`tf_log kind=lesson`) and continue.

## Along the way
- The plan turned out wrong — don't deviate silently: `tf_task action=plan` + `tf_log` what you changed and why.
- An owner addendum (from a hook or in the chat) — first into the task, then onward.
- A critical question — `tf_inbox action=ask`, the branch goes waiting, take something else.
- Need information from the internet (documentation, versions, prices, how to do X) → researcher: `tf_dispatch role=researcher`. Don't search yourself.
- `tf_save` reported `skipped_big` — heavy new files didn't make it into the save point. Usually they belong in `.gitignore`; add them and move on.
- Mass repetitive draft work (test data, fixtures, a digest of a long log) → `tf_util action=nemotron`: this doesn't spend the Claude limit. Don't give it secrets, texts for the owner, or decisions.
- "Done" only after a real check: tests passed, and for interfaces and services — a live run (screenshot, request, restart). What you didn't check live — say so in the report.

All steps done → `taskflow:tf-finish`.
