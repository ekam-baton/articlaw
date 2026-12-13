# Resuming work, and landing safely when usage runs out

Works from a smartphone and chat sessions alone: GitHub and the handoff files are the only shared memory. No local computer, terminal or Git installation is needed by the owner. Goal: continue building without rereading the project (budget about 20 KB of reading; do not read the whole specification or guide).

## Start prompts (paste into a new session)

New task:
```
Work only in ekam-baton/articlaw. Read AGENTS.md, then follow docs/RESUME.md.
Do not read the full specification or task guide.
Next task: <T-0xx, or "the next READY task in docs/TASKS.md">.
```
Continue an unfinished (PARTIAL) task, for example after another account hit its limit:
```
Work only in ekam-baton/articlaw. Read AGENTS.md, then follow docs/RESUME.md.
Continue task <T-0xx> on its existing branch. Read docs/agent_handoff/<T-0xx>.md first,
verify the real branch state on GitHub, then follow its "Exact next steps".
Do not recreate or overwrite committed work.
```

## Start protocol
1. Read `AGENTS.md` first. Then fetch or clone the repo (`git fetch --all --prune`; `git checkout main && git pull`).
2. Ledger files can lag GitHub. Confirm before trusting a status: list PRs (`gh api 'repos/ekam-baton/articlaw/pulls?state=all' --jq '.[]|[.number,.state,.merged_at,.head.ref]'`), the branches, and the latest CI result on the branch and on `main`. Do not assume a task is merged or tested without that evidence.
3. Check for in-flight work: open PRs, `task/*` branches, the Agent / branch column in docs/TASKS.md. If your task has a branch or open PR and its handoff says `COMPLETE`, stop and tell the owner. **If it says `PARTIAL`, continue that task on that same branch** (below). Never start a second copy.
4. Read, in this order: `PROJECT_STATUS.md`, your row in `docs/TASKS.md`, your task's section in `docs/IMPLEMENTATION_TASK_GUIDE.md`, only the `MS §n` sections it cites, `docs/agent_handoff/T-0xx.md` for each dependency, and for a PARTIAL task its own handoff.
5. New task: branch `task/T-0xx-short-name` from the latest `main`. One task per branch and PR.
6. Run `python -m pip install -e ".[dev]"` and the full checks (see README) before changing anything, so you know the baseline.

## Continuing a PARTIAL task (next account)
1. Check out the existing task branch; compare the latest pushed commit with the SHA in the handoff (`git log -3`, `git status`). If they differ, work out why before editing; the handoff may be older than the branch.
2. Read every commit message and diff since the base commit. Understand it. Never recreate work that is already committed and never overwrite it without understanding it.
3. Re-run the checks and compare with the handoff's results. Anything the handoff calls failing or unverified is the first thing to resolve.
4. Do the handoff's "Exact next steps" in order. Keep the same branch and PR. Update the same handoff file (do not start a second one).

## During work
- Checkpoint: commit and push after every meaningful step (a passing test, a finished file), at least every 30 to 45 minutes of work. You usually cannot see your usage, so the last push is your real safety net.
- Stay inside the task's allowed files. Put questions in the handoff record.
- Never leave work only in the sandbox. Work that is not on GitHub is lost when the session ends.

## Safe landing (mandatory at about 90% usage)
**Trigger.** About 90% of your usage allowance is consumed, or you get the first usage warning, or another reasonable sign the limit is close (for example the session shows a limit notice, or has become very long). If no exact percentage is visible to you, say that you are acting on the first warning or sign. Never state a percentage you cannot observe.

**Then, in this order:**
1. **Stop new work.** Do not start a new feature, task, refactor or investigation. Do not spend the remaining allowance on extra functionality.
2. **Inspect.** `git status` and `git diff`: read every modified and untracked file. Identify what is complete, what is incomplete, broken or unverified. Do not delete or revert anything silently.
3. **Check.** Run the relevant tests and linters (`ruff check .`, `ruff format --check .`, `mypy`, `pytest`, `python scripts/secret_scan.py`). Record exact results, including failures. Stage with `git add -A` before the secret scan, because it scans tracked files only.
4. **Save.** Commit to the existing task branch. Completed, passing work gets a normal message. Incomplete or failing work still gets committed, with the message prefix `WIP(T-0xx):` and a failing test left visible rather than hidden, so nothing is lost. Never commit secrets, `.env` files or client data. Never push to `main`.
5. **Push** the branch. Then **verify** it reached GitHub: `git ls-remote origin <branch>` (or the branch page) must show the SHA you committed. Only then may you say it is saved.
6. **Write the handoff** at `docs/agent_handoff/T-0xx.md` from `TEMPLATE.md`, commit and push it as the last commit. Outcome is `PARTIAL` unless every acceptance criterion is genuinely met with evidence. In the handoff, record the latest pushed SHA verified in step 5 (the commit before the handoff commit; a file cannot contain its own commit's SHA). After pushing the handoff, verify the branch again and give the owner that final SHA in the chat.
7. **Open or update a draft PR** so the owner can see it on a phone. Say in the body that it is PARTIAL. **Never merge. Never mark ready and never enable auto-merge for an unfinished task.**
8. **Tell the owner**, in the chat, in plain words: task, branch, latest pushed SHA, what is done, what is left, whether everything is saved on GitHub, and the paste-in prompt for the next account (the "Continue" prompt above with the task ID filled in).

Ledger files (`PROJECT_STATUS.md`, `docs/TASKS.md`, `CHANGELOG.md`, `docs/DECISIONS.md`) still follow the rule in AGENTS.md. At a safe landing the handoff file is the source of truth for a PARTIAL task; leave the ledgers for the owner or the next session if another implementation PR is open.

## If GitHub writing is unavailable
If you cannot commit or push (no GitHub link, token or permission, or a push is refused):
1. Stop coding. Do not keep working "for later".
2. Preserve what the interface allows: commit locally, and produce a patch or bundle (`git format-patch` or `git bundle`) and send it as a file in the chat, or give the changed files in the reply if they are small.
3. State plainly which changes have NOT reached GitHub and where they are (sandbox only, patch file, or chat text). Do not report anything as saved that you did not verify on GitHub.
4. Write the full handoff report in the chat (all fields of `TEMPLATE.md`), since it cannot be pushed.
5. Give a recovery procedure the next account can follow without a computer: connect GitHub with write access to `ekam-baton/articlaw`, attach the patch file to the chat, and ask Claude to apply it to the task branch (`git am` or `git apply`), run the checks, push and verify.

## Limits of usage monitoring
Normal Claude chat and coding sessions generally do not show the agent a usage meter. An agent cannot know it is at 90%. This protocol therefore relies on the first warning or another reasonable sign, plus frequent checkpoint pushes, so a sudden stop loses at most the work since the last push. The owner can also say "land safely now" at any moment; treat that as the trigger. Do not claim precision that does not exist.

## Setting up another device or account
Connect GitHub with write access to `ekam-baton/articlaw` only, then paste a start prompt above. No secrets, `.env` files or client data are ever needed or shared.
