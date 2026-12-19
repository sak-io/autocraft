<!-- Rules every role must follow in THIS project (style, frameworks, company standards). Then run: autocraft sync -->

## Documentation is part of every change (autocraft repo)
- Every change updates the docs in the same pull request, by default: user (`docs/user/`), product (`README.md`, `docs/README.md`), tech (`docs/reference/`, the CLI docstring), architecture (`docs/protocol.md`, lifecycle, guardrails), and the examples and README where they apply. See `CONTRIBUTING.md`.
- Search for every name you changed (`grep -rn "<name>" README.md docs examples`) so pages that mention it in passing are updated too.
- The PR description needs a **Docs impact** section: what changed per kind, or `none: <reason>`.
- Before saying a task is done: run `bash scripts/validate.sh` (it runs `scripts/check_docs.py`) and `python3 scripts/test_cli.py`.
- A missing or stale doc is a `[MAJOR]` review finding.
