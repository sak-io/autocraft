#!/usr/bin/env python3
"""Docs checks for the autocraft repository (stdlib only). Documentation is part of every change (CONTRIBUTING.md), so this checks it.

  python3 scripts/check_docs.py                       consistency: the docs agree with the code and with each other
  python3 scripts/check_docs.py --base origin/main    also: a change to the framework must change the docs (pull requests)
        --na                                          the change needs no docs (CI passes this when the PR has the `docs-not-needed` label)
        --pr-body-file FILE                           the PR description must have a 'Docs impact' section

Consistency means: every CLI command is in the module docstring and the README; every doc is linked from another doc; every relative
link resolves; the counts in the README diagram match the repository. Exit code 1 on any problem."""
import argparse
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

FRAMEWORK_PATHS = ("bin/", "roles/", "teams/", "workflows/", "templates/", "archetypes/", "capabilities/")  # what ships to users; tests and CI scripts do not
DOC_PATHS = ("README.md", "CONTRIBUTING.md", "docs/")
FENCE = re.compile(r"^```.*?^```", re.M | re.S)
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
    """relative link targets in a markdown file, outside code fences, as resolved paths (anchors dropped)"""
    text = FENCE.sub("", path.read_text(errors="replace"))
    for m in LINK.finditer(text):
        t = unquote(m.group(1).strip("<>")).split("#", 1)[0].split("?", 1)[0]
        if t and not re.match(r"^[a-z][a-z0-9+.-]*:", t) and not t.startswith("/"):
            yield (path.parent / t).resolve(), m.group(1)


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
    linked = set()
    for f in files:
        for target, raw in links(f):
            if target.exists():
                linked.add(target)
            else:
                problems.append(f"{f.relative_to(root)}: broken link ({raw})")
    for f in files:
        if f.relative_to(root).parts[0] == "docs" and f.name != "README.md" and f.resolve() not in linked:
            problems.append(f"{f.relative_to(root)}: not linked from any other doc (add it to docs/README.md or the README)")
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


def check_docs_impact(body):
    """the PR description needs a 'Docs impact' section with at least one real answer (not the empty template)"""
    text = FENCE.sub("", body)
    m = re.search(r"^#+\s*docs impact\b.*$", text, re.I | re.M)
    if not m:
        return ["the PR description has no 'Docs impact' section: say which docs changed (user, product, tech, architecture, examples, README), or `none: <reason>`"]
    section = re.split(r"^#+\s", text[m.end():], maxsplit=1, flags=re.M)[0]
    section = re.sub(r"<!--.*?-->", "", section, flags=re.S)
    answered = [ln for ln in section.splitlines() if ln.strip() and not re.match(r"^\s*[-*]?\s*[^:]{1,80}:\s*$", ln)]
    if not answered:
        return ["the 'Docs impact' section is empty: for each kind of doc say what changed, or `none: <reason>`"]
    return []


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
    framework = [f for f in files if f.startswith(FRAMEWORK_PATHS)]
    docs = [f for f in files if f in DOC_PATHS or f.startswith(DOC_PATHS)]
    if framework and not docs and not na:
        problems.append(f"{len(framework)} framework file(s) changed (e.g. {framework[0]}) but no documentation did. Update the user, product, tech and "
                        "architecture docs, and the examples and README where they apply (CONTRIBUTING.md). If truly none is needed, add the `docs-not-needed` label and say why.")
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
