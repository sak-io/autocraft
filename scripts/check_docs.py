#!/usr/bin/env python3
"""Docs checks for the autocraft repository (stdlib only). Documentation is part of every change (CONTRIBUTING.md), so this checks it.

  python3 scripts/check_docs.py                       consistency: the docs agree with the code and with each other
  python3 scripts/check_docs.py --base origin/main    also: a change to the framework must change the docs (pull requests)
        --na                                          the change needs no docs (CI passes this when the PR has the `docs-not-needed` label)
        --pr-body-file FILE                           the PR description must have a 'Docs impact' section

Consistency means: every CLI command is in the module docstring and the README; every doc can be reached by following links from README.md
or docs/README.md (two docs that only link to each other do not count); every relative link resolves (inline, and reference-style
`[x]: path`; links in code are ignored); the counts in the README diagram match the repository.
The pull request checks: a change to the framework must change the docs (README, CONTRIBUTING, docs/ or examples/); the description needs a
'Docs impact' section in which every kind of doc listed in the PR template has an answer. Exit code 1 on any problem."""
import argparse
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

FRAMEWORK_PATHS = ("bin/", "roles/", "teams/", "workflows/", "templates/", "archetypes/", "capabilities/")  # what ships to users; tests and CI scripts do not
NOT_FRAMEWORK = ("archetypes/README.md", "capabilities/README.md")  # indexes of those folders: editing one is a docs edit, not a framework change
DOC_PATHS = ("README.md", "CONTRIBUTING.md", "docs/", "examples/")  # examples are a kind of doc (CONTRIBUTING.md)
DOC_ROOTS = ("README.md", "docs/README.md")  # every doc must be reachable from one of these
DOC_KINDS = ("user docs", "product docs", "tech docs", "architecture docs", "examples and readme")  # the lines of the PR template's Docs impact section
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,}).*?^ {0,3}\1[`~]*[ \t]*$", re.M | re.S)
INLINE_CODE = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)", re.S)
REF_DEF = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*(<[^>]+>|\S+)", re.M)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
PLACEHOLDERS = {"tbd", "todo", "?", "...", "\u2026", "-", "fixme"}
LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+\"[^\"]*\")?\s*\)")


def md_files(root):
    """README, CONTRIBUTING and the docs, skipping what git ignores (installs generate docs/architecture and similar there)"""
    out = [p for p in (root / "README.md", root / "CONTRIBUTING.md") if p.exists()]
    if not (root / "docs").is_dir():
        return out
    r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "docs"], cwd=str(root), stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return out + sorted(root / x for x in r.stdout.splitlines() if x.endswith(".md"))
    return out + sorted((root / "docs").rglob("*.md"))


def links(path):
    """relative link targets in a markdown file as resolved paths (anchors dropped): inline `[x](t)` and reference definitions `[x]: t`;
    text inside code fences and inline code is ignored"""
    text = INLINE_CODE.sub("", FENCE.sub("", HTML_COMMENT.sub("", path.read_text(errors="replace"))))
    raws = [m.group(1) for m in LINK.finditer(text)] + [m.group(1) for m in REF_DEF.finditer(text)]
    for raw in raws:
        t = unquote(raw.strip("<>")).split("#", 1)[0].split("?", 1)[0]
        if t and not re.match(r"^[a-z][a-z0-9+.-]*:", t) and not t.startswith("/"):
            yield (path.parent / t).resolve(), raw


def subcommands(root):
    r = subprocess.run([sys.executable, str(root / "bin" / "autocraft"), "--help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    m = re.search(r"\{([a-z][a-z,\-]+)\}", r.stdout)
    return m.group(1).split(",") if m else []


def check_consistency(root):
    root = Path(root).resolve()
    problems = []
    cli = (root / "bin" / "autocraft").read_text()
    doc = cli.split('"""')[1] if cli.count('"""') >= 2 else ""
    readme = (root / "README.md").read_text() if (root / "README.md").exists() else ""
    cmds = subcommands(root)
    if not cmds:
        problems.append("could not read the CLI's subcommands from `bin/autocraft --help`")
    for c in cmds:
        if not re.search(rf"autocraft\s+(?:[\w\-]+\|)*{re.escape(c)}(?![\w-])", doc):
            problems.append(f"bin/autocraft: the module docstring does not list the `{c}` command")
        if not any(re.search(rf"(?<![\w-]){re.escape(c)}(?![\w-])", line) for line in readme.splitlines() if line.lstrip().startswith("|") and "autocraft" in line):
            problems.append(f"README.md: the command table does not mention `autocraft {c}`")
    files = md_files(root)
    known = {f.resolve() for f in files}
    graph = {f.resolve(): set() for f in files}  # which docs each doc links to
    for f in files:
        for target, raw in links(f):
            if target.exists():
                if target in known and target != f.resolve():
                    graph[f.resolve()].add(target)
            else:
                problems.append(f"{f.relative_to(root)}: broken link ({raw})")
    reached = set()
    todo = [(root / r).resolve() for r in DOC_ROOTS if (root / r).exists()]
    while todo:
        x = todo.pop()
        if x not in reached:
            reached.add(x)
            todo += graph.get(x, ())
    linked_by_anyone = {t for src, ts in graph.items() for t in ts}
    for f in files:
        rel = f.relative_to(root)
        if rel.parts[0] == "docs" and str(rel) != "docs/README.md" and f.resolve() not in reached:
            if f.resolve() in linked_by_anyone:
                problems.append(f"{rel}: not reachable from README.md or docs/README.md (it is linked only from docs that are not reachable themselves)")
            else:
                problems.append(f"{rel}: not linked from any other doc (add it to docs/README.md or the README)")
    # the counts in the README diagram
    counts = {
        "archetypes": len([d for d in (root / "archetypes").iterdir() if d.is_dir()]) if (root / "archetypes").is_dir() else None,
        "roles": len(list((root / "roles").glob("*.md"))) if (root / "roles").is_dir() else None,
        "teams": len(list((root / "teams").glob("*.md"))) if (root / "teams").is_dir() else None,
    }
    for pat, keys in ((r"(\d+) archetypes", ("archetypes",)), (r"(\d+) roles\s*\S+\s*(\d+) teams", ("roles", "teams"))):
        m = re.search(pat, readme)
        if not m:
            if readme:
                problems.append(f"README.md: could not find the count of {' and '.join(keys)} (expected a phrase like '{counts[keys[0]]} {keys[0]}'); update scripts/check_docs.py if the wording changed on purpose")
            continue
        for key, said in zip(keys, m.groups()):
            if counts[key] is not None and int(said) != counts[key]:
                problems.append(f"README.md says {said} {key}, but the repository has {counts[key]}")
    return problems


def kind_line(line):
    """(kind, answer) for a bullet like `- User docs (docs/user): updated the guide`, else None"""
    m = re.match(r"^\s*[-*]\s*([^:(]{1,60}?)\s*(?:\([^)]*\))?\s*:\s*(.*?)\s*$", line)
    return (m.group(1).strip().lower(), m.group(2)) if m else None


def weak_answer(answer):
    a = answer.strip().strip("`*_ ").lower()
    if not a or a in PLACEHOLDERS:
        return "is empty or a placeholder"
    if a in ("none", "n/a", "na"):
        return "says none without a reason (write `none: <reason>`)"
    return None


def check_docs_impact(body):
    """the PR description needs a 'Docs impact' section: every bullet of the template's kinds must be answered (not empty, not TBD), and
    if any of the template's kinds is there, all of them must be. A heading inside an HTML comment does not count."""
    text = FENCE.sub("", HTML_COMMENT.sub("", body.replace("\r\n", "\n")))
    m = re.search(r"^#+\s*docs impact\b.*$", text, re.I | re.M)
    if not m:
        return ["the PR description has no 'Docs impact' section: say which docs changed (user, product, tech, architecture, examples, README), or `none: <reason>`"]
    section = re.split(r"^#+\s", text[m.end():], maxsplit=1, flags=re.M)[0]
    lines = [ln for ln in section.splitlines() if ln.strip()]
    problems, seen, answered = [], set(), 0
    for ln in lines:
        kl = kind_line(ln)
        kind, answer = kl if kl else ("", re.sub(r"^\s*[-*]?\s*", "", ln))
        why = weak_answer(answer)
        if why:
            if kl:  # a labelled bullet that is left blank or says TBD
                problems.append(f"'Docs impact': '{ln.strip()}' {why}")
        else:
            answered += 1
        known = next((k for k in DOC_KINDS if kind.startswith(k) or (kind and k.startswith(kind))), None)
        if known:
            seen.add(known)
    if not answered:
        return ["the 'Docs impact' section is empty: for each kind of doc say what changed, or `none: <reason>`"]
    if seen:
        missing = [k for k in DOC_KINDS if k not in seen]
        if missing:
            problems.append(f"'Docs impact': no line for {', '.join(missing)}; say what changed or `none: <reason>` for each kind")
    return problems


def changed_files(root, base):
    r = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        raise SystemExit(f"could not diff against {base}: {r.stderr.strip()}")
    return [x for x in r.stdout.splitlines() if x]


def check_changed(root, base, na=False, body=None):
    problems = []
    if body is not None:
        problems += check_docs_impact(body)
    files = changed_files(root, base)
    framework = [f for f in files if f.startswith(FRAMEWORK_PATHS) and f not in NOT_FRAMEWORK]
    docs = [f for f in files if f.startswith(DOC_PATHS)]
    if framework and not docs and not na:
        problems.append(f"{len(framework)} framework file(s) changed (e.g. {framework[0]}) but no documentation did. Update the user, product, tech and "
                        "architecture docs, and the examples (examples/) and README where they apply (CONTRIBUTING.md). If truly none is needed, add the `docs-not-needed` label and say why.")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--base")
    ap.add_argument("--na", action="store_true")
    ap.add_argument("--pr-body-file")
    a = ap.parse_args()
    problems = check_consistency(a.root)
    if a.base:
        body = Path(a.pr_body_file).read_text() if a.pr_body_file else None
        problems += check_changed(a.root, a.base, a.na, body)
    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if problems:
        sys.exit(1)
    print("docs check passed")


if __name__ == "__main__":
    main()
