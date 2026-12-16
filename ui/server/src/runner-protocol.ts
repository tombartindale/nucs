// What a remote runner and this server must agree on. Shared by both sides (runner.ts sends
// it with every claim; runner-api.ts refuses jobs to a runner that differs) so a server deploy
// doesn't strand a runner that nobody can easily reach: only a protocol change does.

/** Bump this, and only this, when a runner on the previous protocol would do the wrong thing:
 *  - the job spec claim returns, or what events/complete accept or reply (runner-api.ts, runner.ts);
 *  - the hand-off archives (tooling/bcn/commands/bundle.py: what create snapshots, what
 *    collect packs, what apply accepts);
 *  - JobArgs a runner must turn into bcn flags (bcnArgv) for a remote-routable command;
 *  - bcn's own flags or env for those commands, in a way an older bcn would misread.
 *  A different build on the same protocol is still given jobs; Admin > Runners shows it as an
 *  older build, and Watchtower on the runner machine (deploy/runner) brings it up to date. */
export const RUNNER_PROTOCOL = 1;

/** Built into the image (Dockerfile, BEACON_VERSION: the commit). 'dev' when built locally. */
export const SERVER_VERSION = process.env.BEACON_VERSION || 'dev';

/** Whether this server gives jobs to a runner that last reported this protocol and build. A runner
 *  from before protocols existed (protocol null) must still be on exactly this build. */
export function runnerCompatible(protocol: number | null, version: string): boolean {
  if (protocol !== null) return protocol === RUNNER_PROTOCOL;
  return SERVER_VERSION === 'dev' || version === SERVER_VERSION;
}
