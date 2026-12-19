# Contributing to autocraft

This file applies to everyone who changes this repository: people and AI agents, in any tool.

## The rule: documentation is part of every change

**Every change updates the documentation in the same pull request, by default.** Docs are not a follow-up and not "if needed". A change is not done, and a reviewer should not approve it, until the docs match.

Update each kind of doc the change affects:

| Kind | Where | Update it when the change touches |
|---|---|---|
| **User** | `docs/user/` (guide pages, glossary, kickoff and vibe-coder pages) | anything a person using autocraft sees or does: commands, workflows, prompts, install steps, the FAQ |
| **Product** | `README.md`, `docs/README.md` | what autocraft does and for whom: features, the command table, counts of roles, teams and archetypes, supported tools |
| **Tech (reference)** | `docs/reference/` including `docs/reference/tools/`, the CLI docstring and `--help` | how a feature works: formats, config keys, checks, per-tool behavior, limits |
| **Architecture** | `docs/protocol.md`, `docs/reference/lifecycle.md`, `docs/reference/orchestration-patterns.md`, `docs/reference/guardrails.md` | how the framework is built and what is enforced versus only instructed |
| **Examples** | `examples/` | a behavior or output an example shows or depends on |
| **README** | `README.md` | whenever it describes the thing you changed, even briefly |

"Where applicable" means you looked at each row and decided. Examples and the README are the ones most often skipped, so check them last, on purpose.

## How to do it

1. Before you open the PR, go down the table above for your change and edit what applies. Search for the names you changed (`grep -rn "<name>" README.md docs examples`) so you also catch pages that mention it only in passing.
2. Fill in **Docs impact** in the PR description (the template has it): for each kind, say what changed, or write `none: <reason>`. A blank is not an answer.
3. Run the checks:

```
bash scripts/validate.sh        # includes the docs consistency check
python3 scripts/test_cli.py
```

## What is checked automatically

`python3 scripts/check_docs.py` (part of `validate.sh`) fails when:

- a CLI command is missing from the module docstring or the README command table;
- a doc cannot be reached from `README.md` or `docs/README.md` by following links (two docs that only link to each other do not count), or a relative link is broken. Inline links and reference-style links (`[x]: path`) are checked; links written inside code (backticks or fenced blocks) are ignored;
- the counts in the README diagram (roles, teams, archetypes) no longer match the repository.

On pull requests, CI also fails when files under `bin/`, `roles/`, `teams/`, `workflows/`, `templates/`, `archetypes/` or `capabilities/` (what ships to users) change and no documentation file does, and when the PR description has no **Docs impact** section. Documentation files are `README.md`, `CONTRIBUTING.md`, anything under `docs/` and anything under `examples/` (the Examples row above). `archetypes/README.md` and `capabilities/README.md` are indexes: editing them is not a framework change by itself. In **Docs impact**, every line the PR template lists (user, product, tech, architecture, examples and README) must have an answer: what changed, or `none: <reason>`. A blank, `TBD`, `TODO` or a bare `none` is not an answer. Changes to tests and CI scripts under `scripts/` are not gated. If a change truly needs no docs (for example an internal refactor with no visible effect), write `none: <reason>` on each line and add the `docs-not-needed` label. PRs opened by bots (dependency updates) are skipped.

These checks catch the obvious misses. They cannot tell whether the docs are *right*, so reviewers read the docs in the diff as carefully as the code.

## For agents

The same rule is in the protocol for projects built with autocraft ([Definition of Done](docs/protocol.md)), in the `developer`, `pr-reviewer` and `technical-writer` roles, and in this repository's own team rules. A missing or stale doc is a `[MAJOR]` review finding.

## Other rules

- Humans merge. Agents never merge to `main`.
- Tests ship with every behavior change; never skip or disable a check to get green.
- The framework stays tool-neutral: policy lives in the protocol and the roles, and tool-specific files only enforce it.
