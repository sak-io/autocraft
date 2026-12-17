# The workflow blueprint (opt-in)

The blueprint describes the team's workflow as a small file, `.autocraft/blueprint.yaml`, so `autocraft doctor` can check it. It lists the stages (spec, architecture, build, release and so on), who does each one, where a human must approve, how many review rounds are allowed, and what comes next.

It is optional. Nothing changes until you ask for it:

```
autocraft blueprint init      # writes .autocraft/blueprint.yaml, once
autocraft doctor              # now also checks the blueprint
autocraft blueprint check     # only the blueprint
```

## What it is, and is not

- **Policy stays in the protocol.** `docs/protocol.md` is the rulebook. The blueprint describes the same flow as data. It can make the rules stricter. It cannot make them looser, and `doctor` fails if it tries.
- **It is yours.** `init` writes the file once. `sync` never overwrites it, it is not in the manifest, and it is not marked as generated. Edit it freely and commit it.
- **It is not a runner.** Nothing executes the blueprint. Your AI tool still follows the roles and workflows. The file makes the flow checkable and gives a future exporter (see [software factory](software-factory.md)) something to read.
- **The PR labels stay hand-written.** The label chain (`agent:ready` to `agent:release-ready`) lives in protocol section 4. A stage can list its `labels`, and `doctor` cross-checks them against the protocol so the two cannot drift silently.

## What `doctor` checks

Problems (exit code 1):

| Rule | Why |
|---|---|
| `release` exists, is `actor: human`, has no `role`, takes only `actor`, `exit`, `next` and `labels` (so it cannot be `optional`, reviewed or delegated), and is not the `start` stage | Agents never merge or release, and the human step cannot be skipped |
| No `end: true` stage can be reached without passing `release` | There is no route around the human |
| Every `review` has `on_exceed: needs-human` | Review loops escalate; they do not run forever |
| `review.max_rounds` is a number no larger than `max_review_rounds`, or `config` | A blueprint can tighten, not loosen |
| The stages `spec`, `architecture` and `onboarding` exist (mark them `optional: true` if your team has no such role), and the gates the protocol requires stay on them: spec at level 1, architecture at levels 1 and 2, onboarding at level 1. A stage run by `requirements-analyst`, `architect` or `repo-onboarder` needs the same gate, so renaming does not dodge it | Protocol section 6 |
| A stage done by a builder has a `review` | Independent review is not optional |
| Every `next` and `on_anomaly.then` names a real stage; every stage is reachable from `start` and can lead to `release` (stages after the release are exempt); a stage with no way forward is marked `end: true` | No dead ends, orphans or loops with no way out |
| Roles are real (`autocraft list roles`, your custom roles, or the aliases below) | Catches typos |
| No unknown keys; `schema` is `autocraft-blueprint/v0`; the file parses | Catches typos |
| A stage's `labels` exist in the protocol's PR state machine | Cross-check |

Warnings (exit code stays 0):

- A non-optional stage whose role is not in your team, so nobody owns it.
- A PR label in the protocol that belongs to no stage.

## Format

A small YAML subset, parsed with the standard library only: comments, `key: value`, nested blocks, `- ` lists and inline `{ }` and `[ ]`. Quote text that contains a colon. Anything else is reported with its line number rather than guessed at: block mappings inside list items (write `- { to: stage }`), nesting deeper than 20 levels, and so on. A malformed file is reported as a problem; it never crashes `doctor`.

```yaml
schema: autocraft-blueprint/v0
name: default
start: spec
stages:
  build:
    role: builder                       # a role id, or an alias
    review: { by: reviewer, max_rounds: config, on_exceed: needs-human }
    writes: [".autocraft/work/*/plan.md"]
    exit: "reviewer VERDICT: APPROVED and CI green on the latest commit"
    labels: [agent:ready, agent:in-progress, agent:needs-review, agent:changes-requested, agent:approved]
    next:
      - { to: pre-release }
```

| Key | Meaning |
|---|---|
| `role` | A role id, or `builder` (any developer role in your team) or `reviewer` (`pr-reviewer` or `qa-engineer`) |
| `actor` | Only `human`. Set exactly one of `role` or `actor` |
| `optional` | `true`: the stage is skipped when your team has no such role. This is how lean teams collapse stages |
| `reads`, `writes`, `exit` | The artifacts the stage consumes and produces, and its exit condition (documentation for now) |
| `gate` | `{ human: true }` or `{ human: { when: { autonomy_level: [1, 2] } } }` |
| `review` | `{ by, max_rounds, on_exceed: needs-human }` |
| `next` | A list of `{ to: stage }` |
| `on_anomaly` | `{ write: path, then: stage }`: where an incident re-enters the flow |
| `labels` | The PR state labels that belong to the stage |
| `end` | `true` on the final stage |

The default file is `templates/blueprint/blueprint.yaml`, and its comments explain each field.

## Why it exists

The lifecycle table, the label state machine and the feedback-loop diagram describe one flow in three places, all in prose. The blueprint is a single machine-readable copy that the checks above can verify, and it is the first step of the plan in [software factory](software-factory.md).
