# Task brief template (architect or owner to implementing agent)

Keep it under one page. Do not paste the specification; cite sections.

```
Task: T-0xx <title>               Risk tier: R1/R2/R3
Repository: ekam-baton/articlaw only. Branch: task/T-0xx-<name>. Base: main @ <SHA>.
Read: AGENTS.md; docs/TASKS.md entry T-0xx; guide section T-0xx; MS §<n>, §<n>;
      handoffs of dependencies: <list or none>.
Allowed to change: <explicit file/folder list>. Everything else is out of scope.
Objective: <one or two sentences>.
Acceptance criteria: <copied from docs/TASKS.md / guide>.
Tests required: <targeted tests first; full suite before handoff>.
Out of scope: <what NOT to do>.
Optional components: <state whether OCRia / BitNet are involved; core must work without them>.
Finish: write docs/agent_handoff/T-0xx.md (template). Do not merge. Report files changed,
tests and results, assumptions, limitations, recommended next task.
```

## Review request template (second AI, R3 tasks)

```
Review only. Do not rewrite or regenerate the implementation.
Diff: <link or pasted diff>. Task criteria: <copied>. Focus: security, correctness, money handling,
policy and audit integrity, unnecessary complexity.
Return findings as: severity (BLOCKER/MAJOR/MINOR) | file:line | problem | suggested fix.
End with a verdict: approve / approve with changes / reject.
```
