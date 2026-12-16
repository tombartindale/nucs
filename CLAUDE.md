# Instructions for Claude

## Branching, committing and merging

Each change gets its own branch, merged back into `main` when done.

1. **Branch** off an up-to-date `main`. Use a short kebab-case name for the change, e.g. `prompter-knob-pad` or `qa-earlier-version`.
2. **Check before committing.**
   - Run `npm run typecheck` in `ui/`.
   - Run the server tests with `npm test` in `ui/`. They need `DATABASE_URL` pointing at a throwaway Postgres, never the dev stack's, because the tests wipe tables. See `ui/server/test/harness.ts`.
   - Run the Python tests under `tooling/tests` if `tooling/` changed.
   - If a change alters a contract fixture (`ui/server/test/contract/*.json`) on purpose, re-record the fixture in the same change.
3. **Commit.** Usually one commit per change. Stage only the files belonging to the change: leave unrelated local edits (e.g. `TODO`) alone.
   - Subject: imperative, sentence case, no trailing full stop, describing the effect (e.g. "Drive the teleprompter from a knob pad").
   - Body: wrapped prose saying what changed for the user and why, including anything non-obvious (new DB columns, fixtures, protocol bumps).
4. **Merge** into `main` with `git checkout main && git merge --no-ff <branch> -m "Merge <branch> into main"` (that message, not git's default "Merge branch ..."). Keep the branch afterwards; don't delete it.
5. **Don't push.** The user pushes `main` themselves.

## Remote runner protocol (`RUNNER_PROTOCOL`)

The remote runner is on a machine that is hard to reach, and the server refuses jobs to a runner whose protocol differs from its own. Any bump strands that runner until Watchtower updates it, so bump only when needed, but never skip a bump that is needed.

The constant is in `ui/server/src/runner-protocol.ts`.

**When a change touches any of these, decide whether to bump:**
- `ui/server/src/runner-api.ts` and `ui/server/src/runner.ts`: the job spec `claim` returns, and what `events` and `complete` accept or reply.
- `tooling/bcn/commands/bundle.py`: what `create` snapshots, what `collect` packs, what `apply` accepts.
- `bcnArgv` in `ui/server/src/bcn-invoke.ts`, and `JobArgs` for any command that can run on a runner (`bcn bundle <root> specs`). The runner builds bcn's argv itself.
- bcn flags or env vars used by those commands, where an older bcn would misread or ignore the new ones.

**Bump when** a runner still on the previous build would fail, misread a job, or produce outputs the server would apply wrongly. Examples:
- The runner needs a new required field in the spec.
- The runner must honour a new arg.
- The archive layout changed.
- `apply` no longer accepts what an older `collect` produces.

**Don't bump for** other changes, such as:
- server-only or UI changes;
- additive, optional fields an older runner can ignore safely;
- bcn changes that only alter output content, such as compose quality or bug fixes. Those reach the runner when Watchtower updates it.

**How:**
1. Increment the integer by 1. Never reuse or decrease a number.
2. Ship the runner side and the server side of the change in the same commit.
3. Say in the commit message that it bumps `RUNNER_PROTOCOL` and why.
4. Tell the user that runners will be refused jobs until Watchtower updates them, which takes about 5 minutes. Meanwhile "auto" commands run on the server and "runners only" commands wait.

If unsure, tell the user what changed and ask them rather than guessing.
