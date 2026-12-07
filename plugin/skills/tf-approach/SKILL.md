---
name: tf-approach
description: Choosing the BEST approach to a normal or complex task in Task-Flow — research, 3 options, cold critique by a subagent, a plan by phases with a description of each step for the executor. Load before planning a task.
---

# Approach and plan

## 1. Study what's needed
- `.project/PASSPORT.md` is the map. Using it, open only the `modules/`, `servers/`, `knowledge/` files that concern the task. `tf_status` will show outdated memory files: if one disagrees with the code, trust the code and fix the file.
- A wide search ("where and how X is built", more than ~10 files) — a scout: `tf_dispatch role=scout`. It returns a digest with paths.
- A map of specific files without reading them in full: `tf_util action=context_pack files=[…]`.
- The task touches `decisions.md` — read it; don't overturn what was decided without a strong reason.
- Library versions, API limits, prices — check by search or documentation, not from memory.
- An area where ready-made solutions surely exist → one skill search (`taskflow:tf-skills`).

## 2. Choosing an approach
The goal is not the first thing that comes to mind and not the easiest, but the best result for the owner.

**Normal:** 2–3 options briefly, a choice, 2–4 lines in `approach`.

**Complex:**
1. Three genuinely different approaches; at least one is "how the best specialist or a top product would do it". For a new architecture or a new project, the options are prepared by the architect (`tf_dispatch role=architect`).
2. Compare by the result for the owner: how well it solves the real goal; convenience, speed, reliability; ease of extension; complexity and cost — only as a tie-breaker between equals.
3. Check yourself: "Would I do it this way for myself and with my own money?" and "What will be annoying in a week?".
4. **Cold critique — mandatory:** `tf_dispatch role=critic`, in task: the project in 1–3 lines, what the owner wants and "Done when", constraints from rules and decisions, the chosen approach and the rejected options. The critic answers with a verdict and up to 5 remarks "Why not B?".
5. Answer each remark: **accepted** → what you changed; **rejected** → a concrete argument ("harder to do" is not an argument if the option is noticeably better in result). The approach changed noticeably → a second round. Two at most. A rejected important remark → `decisions.md`.
6. Two options are equal but give the owner a different result → a critical question.
7. The task as a whole is a bad idea — say so plainly and suggest something better.

Record everything in the task: `tf_task action=update fields={approach:"Options… Chosen… Critique: … Outcome: …"}`.

## 3. Plan
- **Small:** 1–2 steps. **Normal:** one phase. **Complex:** 2–6 phases of 2–8 steps; more than that — split into two tasks.
- A phase gives a working, checkable result. The riskiest and least clear goes earlier; then foundation → logic → interface → polish.
- A step is one logical change that an executor can do in 20–30 model calls: **up to 5 files**, with a check command. Bigger — split it (the tool will reject the plan with "split into steps"). The last step of each phase is "Check phase: <what exactly>", the last step of the plan is "Check that everything works as a whole". Check steps must have titles starting with "Check".
- A big rework → the first step: a branch `rebuild-<name>`.

**Every step for the executor comes with a full description** (without `do`, `files` (up to 5), `done_when` and `check` the plan won't be accepted):
```
{"title": "…", "kind": "code|test|docs|config|refactor|research|ops",
 "complexity": 1–5, "risk": true|false,
 "brief": {"do": "what exactly to do", "files": ["which files"], "done_when": "how to tell it's done",
           "check": "check command (or \"manual: what to look at\")", "dont_touch": ["what not to touch"]}}
```
- `complexity`: 1–2 — simple and obvious; 3 — medium, several connections; 4–5 — hard, subtle logic. `risk: true` — data, money, permissions, security, migrations, server. This determines the model (project table) and review: risky goes to Opus high with review right away. Estimate honestly: overestimating wastes the limit, underestimating gets you bugs.
- Steps of one phase that don't share files are done by executors in parallel — spread files across steps where it's natural.
- New code only with tests: the test is part of the same step or goes as a separate step next to it.

`tf_task action=plan phases=[…]`. In the chat, 3–6 lines: task, approach, what changed after the critique. And straight to `taskflow:tf-execute`.
