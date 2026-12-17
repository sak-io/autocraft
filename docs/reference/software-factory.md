# autocraft and the software factory pattern

A "software factory" is a repeatable system in which agents do defined work and pass the result through checks and human gates, so that a request becomes an accepted change with evidence. Two open efforts describe it:

- [open-software-factory/software-factory](https://github.com/open-software-factory/software-factory): a fast-moving project built around deterministic verification of agent work. Its `osf` CLI is written in Rust. As of December 2026 its README describes a first working "develop job" (read one work item, run a builder agent in a container, run the repository's deterministic checks and a review loop, open pull requests, record a journal), plus linting of prose and skill files, a scan for text that must never reach a public repository, change-risk reporting and a status block on pull requests. Check the repository for its current state.
- [Open Factory Spec (OFS)](https://github.com/warpdotdev/open-factory-spec) from Warp: a declarative, version-controlled description of a factory (`factory.yaml` plus workers, stages, transitions, gates, skills, runners, automations, scorers, benchmarks). Warp publishes it under the MIT License. It is an early specification, so check the repository for its current version.

This page says how autocraft relates to them, what is already aligned, what is missing, and the order in which we would close the gaps. Nothing here changes how autocraft behaves today.

> Status: both efforts are young and their formats are still moving (Warp's own docs show `agents/<name>/agent.md` for existing factories and `workers/<name>/worker.md` for new ones, with `schemaVersion: v1alpha1`; `v1alpha2` is accepted as an alias, and the two layouts cannot be mixed). Treat the mapping below as a plan to revisit, not a compatibility claim. It was written from the projects' public READMEs, blog posts and docs, not from the normative `SPEC.md`.

## Where autocraft sits

autocraft is the **team and protocol layer**: roles, workflows, written rules and committed artifacts, exported to the AI tool you already use. It has no runtime of its own. A factory runtime (a service that triggers runs, provisions sandboxes and routes work) is a different layer. The aim is for autocraft to be the neutral place where the team is *authored*, so that a runtime could load it. autocraft does not plan to build that runtime (see roadmap step 5).

## Concept mapping

| Factory concept | autocraft today | Aligned? |
|---|---|---|
| Traceable chain: intent, work, verification, delivery, evidence | Artifact chain in [protocol section 17](../protocol.md) (intent, spec, plan, review), handoff blocks ([section 2](../protocol.md)) and the release checklist (`templates/release/release-checklist.md`), all committed | Yes. Production evidence is the weakest link (see roadmap) |
| Human gates | Spec gate at `autonomy_level` 1, `needs-human` after `max_review_rounds`, production gate with `RELEASE_APPROVAL`, humans merge | Yes. Only the production gate is enforced by hooks (Claude Code, Cursor, Gemini CLI); the others are protocol instructions |
| Foreman that routes work | The main session coordinates roles; a role cannot call another role | Partly. Routing is done by the session, not declared |
| Workers / agents | The 22 role files in `roles/`, grouped into 10 teams | Yes |
| Stages and transitions | Lifecycle and the PR label state machine ([protocol section 4](../protocol.md)); an opt-in [blueprint](blueprint.md) describes the stages as data that `doctor` checks | Partly. The label chain stays hand-written |
| Skills | Workflows and capabilities, exported as each tool's skills or commands | Yes |
| Scorers and benchmarks | `templates/evals/` runner and an opt-in `agent-evals.yml` | Partly. Single format of our own |
| Metrics and dashboard | `autocraft metrics` from git history | Partly. No per-stage view |
| Runners (sandboxes) | None. Your tool or CI runs the agent | No (by design) |
| Automations, webhooks, work sources | None beyond opt-in GitHub Actions templates | No (by design) |
| Factory definition reviewed like code | `.autocraft/` is committed; `sync` regenerates tool files; changes go through PRs | Yes |

## Differences worth keeping

- **Throughput vs steering.** Factory projects aim at work arriving from a tracker or chat and a PR coming out. autocraft is built around a person steering a team, including a beginner who does not know what to ask for. We keep that.
- **Tool neutrality.** autocraft works in nine tool formats and must not depend on one vendor's runtime. Any factory format is an export target, not the source of truth.
- **Separation of duties.** The author never approves its own code and an agent never merges. That is a design rule here, not a runtime setting.

## Roadmap

Each step is useful on its own and none requires the next.

1. **Position (this page).** Say plainly how autocraft relates to the pattern.
2. **Workflow as data (done, opt-in).** The [blueprint](blueprint.md) describes stages, transitions and gates in a small neutral file, `.autocraft/blueprint.yaml`, that `autocraft doctor` validates. The protocol stays the policy; the file makes it checkable and exportable. Its shape follows the ideas in OFS blueprints (stages, next-stage rules, gates as human checkpoints) without copying the syntax. The PR label chain stays hand-written and is cross-checked.
3. **Evidence at the end of the chain.** Record what happened after release (deploy result, incident, rollback) as a committed artifact that links back to the intent, and report it in `autocraft metrics` per stage. This is the "production evidence" link that is thin today.
4. **Optional export.** Add `autocraft export --format ofs` that turns roles into worker files, workflows into skills, the blueprint into `factory.yaml`, evals into benchmarks and scorers, and gates into gates. Do this only after OFS leaves v0.1 and the normative `SPEC.md` and JSON schemas have been read and pinned, and generate files the way guardrails are generated: written once, owned by the user, never overwritten by `sync`.
5. **Runtime stays out of scope.** autocraft will not become a scheduler or sandbox service. If a conforming runtime exists, the export is how a team goes from autocraft to it.

## Open questions

- Which OFS version to pin once it is stable, and whether Warp's hosted format and the open spec stay the same.
- Whether a gate in OFS (a question for a person, with a prompt and outputs, per Warp's docs) can map cleanly to autocraft's gates (a PR label and a human decision), or needs an adapter.
- Whether the `osf` CLI's checks (prose and skill linting, public-repo leak scan, change risk) overlap with `autocraft doctor` enough to share a rule set.
