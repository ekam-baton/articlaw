# Resuming work in a new session (any chat, device or account)

Goal: continue building without rereading the project. Budget: about 20 KB of reading. Do not read the whole specification or guide.

## Start prompt (paste into a new session)

```
Work only in ekam-baton/articlaw. Follow docs/RESUME.md.
Do not read the full specification or task guide.
Next task: <T-0xx, or "the next READY task in docs/TASKS.md">.
```

## Start protocol
1. Clone or pull the repo: `git fetch --all --prune`, then `git checkout main && git pull`.
1a. Ledger files can lag GitHub. Before trusting a status, confirm it: `gh api 'repos/ekam-baton/articlaw/pulls?state=all' --jq '.[]|[.number,.state,.merged_at,.head.ref]'` and the latest CI result on `main`. Do not assume a task is merged or tested without that evidence.
2. Check for in-flight work: open PRs and `task/*` branches on GitHub, and the Agent / branch column in docs/TASKS.md. If your task is claimed or has an open PR or branch, stop and tell the owner; do not start a second copy. If it has a `PARTIAL` handoff, continue on that branch.
3. Read, in this order: `AGENTS.md`, `PROJECT_STATUS.md`, your row in `docs/TASKS.md`, your task's section in `docs/IMPLEMENTATION_TASK_GUIDE.md`, only the `MS §n` sections that task cites, and `docs/agent_handoff/T-0xx.md` for each dependency.
4. Branch `task/T-0xx-short-name` from the latest `main`. One task per branch and PR.
5. Run `python -m pip install -e ".[dev]"` and the full checks (see README) before changing anything, so you know the baseline is green.

## During work
- Commit small and push often. Work that exists only on one device or one chat is lost when the session ends.
- Stay inside the task's allowed files. Put questions in the handoff record.

## End of every session (even if the task is unfinished)
1. Run lint, types and tests. Commit and push the branch.
2. Write or update `docs/agent_handoff/T-0xx.md` from `TEMPLATE.md`. If unfinished set Outcome to `PARTIAL` and state: what is done, what is left, the exact next step, and any failing test.
3. Open the PR (draft if unfinished). Never merge; the owner merges.
4. Ledger files (`PROJECT_STATUS.md`, `docs/TASKS.md`, `CHANGELOG.md`, `docs/DECISIONS.md`) follow the rule in AGENTS.md: last commit of a task PR, only if no other implementation PR is open.

## Hitting a usage limit mid-task
Stop starting new work. Commit, push, write the `PARTIAL` handoff as above. The next session resumes from the branch and handoff alone.

## Setting up another device or account
Connect GitHub with write access to `ekam-baton/articlaw` only, clone, and paste the start prompt. No secrets, `.env` files or client data are ever needed or shared.
