#!/usr/bin/env python3
"""Tests for the git-facing parts of bin/autocraft: generated-file markers, the install commit, review-map (+ slices, split script,
verify-guide) and the review-guide config. Stdlib only; every test builds its own throw-away git repository. Run: python3 scripts/test_cli.py"""
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = str(ROOT / "bin" / "autocraft")
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t", PYTHONDONTWRITEBYTECODE="1")
ALL_TOOLS = "claude-code,claude-app,cursor,copilot,gemini-cli,windsurf,cline,agents-md,prompts"


def sh(args, cwd, check=True):
    r = subprocess.run(args, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
    r.out, r.err = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    if check and r.returncode != 0:
        raise AssertionError(f"{args} failed ({r.returncode}): {r.out}{r.err}")
    return r


def git(cwd, *args, check=True):
    return sh(["git", *args], cwd, check)


def cli(cwd, *args, check=False):
    return sh([sys.executable, CLI, *args], cwd, check)


def lines(n, prefix="line"):
    return "".join(f"{prefix} {i}\n" for i in range(1, n + 1))


def write(root, rel, text):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")


def new_repo(base):
    Path(base).mkdir(parents=True, exist_ok=True)
    git(base, "init", "-q", "-b", "main")
    return base


class TempCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.mkdtemp(prefix="autocraft-test-")
        self.tmp = Path(self._td)
        self.addCleanup(shutil.rmtree, self._td, True)


# ---------------------------------------------------------------------------------------------- Claude Code settings and hook
class ClaudeSettingsTests(TempCase):
    def init_project(self):
        proj = self.tmp / "p"
        cli(self.tmp, "init", str(proj), "--tool", "claude-code", "--team", "starter", check=True)
        return proj

    def test_settings_have_deny_rules_and_a_gate_hook(self):
        proj = self.init_project()
        cfg = json.loads((proj / ".claude" / "settings.json").read_text())
        deny = cfg["permissions"]["deny"]
        for rule in ("Read(./.env)", "Bash(git push --force:*)", "Bash(rm -rf:*)"):
            self.assertIn(rule, deny)
        self.assertEqual(cfg["hooks"]["PreToolUse"][0]["matcher"], "Bash")
        self.assertTrue((proj / ".claude" / "hooks" / "production-gate.py").is_file())

    def test_gate_hook_blocks_production_deploy_until_approved(self):
        hook = self.init_project() / ".claude" / "hooks" / "production-gate.py"

        def run(command, **env):
            return subprocess.run([sys.executable, str(hook)], input=json.dumps({"tool_input": {"command": command}}).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(ENV, **env))
        blocked = run("make deploy production")
        self.assertEqual(blocked.returncode, 2)
        self.assertIn(b"release authorization", blocked.stderr)
        self.assertEqual(run("make deploy production", RELEASE_APPROVAL="CHG-1").returncode, 0)
        self.assertEqual(run("make deploy staging").returncode, 0)
        self.assertEqual(run("git status").returncode, 0)

    def test_existing_settings_are_never_overwritten(self):
        proj = self.tmp / "p"
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "settings.json").write_text('{"mine": true}')
        cli(self.tmp, "init", str(proj), "--tool", "claude-code", "--team", "starter", check=True)
        self.assertEqual(json.loads((proj / ".claude" / "settings.json").read_text()), {"mine": True})


class ToolGuardrailTests(TempCase):
    def init_project(self, tool):
        proj = self.tmp / "p"
        cli(self.tmp, "init", str(proj), "--tool", tool, "--team", "starter", check=True)
        return proj

    def run_gate(self, hook, payload, **env):
        return subprocess.run([sys.executable, str(hook)], input=json.dumps(payload).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(ENV, **env))

    def test_cursor_guardrails_are_generated(self):
        proj = self.init_project("cursor")
        hooks = json.loads((proj / ".cursor" / "hooks.json").read_text())
        entry = hooks["hooks"]["beforeShellExecution"][0]
        self.assertEqual(hooks["version"], 1)
        self.assertTrue(entry["failClosed"])
        self.assertTrue((proj / ".cursor" / "hooks" / "production-gate.py").is_file())
        deny = json.loads((proj / ".cursor" / "cli.json").read_text())["permissions"]["deny"]
        self.assertIn("Read(.env*)", deny)
        self.assertIn(".env", (proj / ".cursorignore").read_text().split())
        gate = proj / ".cursor" / "hooks" / "production-gate.py"
        self.assertEqual(self.run_gate(gate, {"command": "make deploy production"}).returncode, 2)
        self.assertEqual(self.run_gate(gate, {"command": "git push --force origin x"}).returncode, 2)
        self.assertEqual(self.run_gate(gate, {"command": "make deploy production"}, RELEASE_APPROVAL="CHG-1").returncode, 0)
        self.assertEqual(self.run_gate(gate, {"command": "git status"}).returncode, 0)

    def test_gemini_guardrails_are_generated(self):
        proj = self.init_project("gemini-cli")
        cfg = json.loads((proj / ".gemini" / "settings.json").read_text())
        hook = cfg["hooks"]["BeforeTool"][0]
        self.assertEqual(hook["matcher"], "run_shell_command")
        self.assertIn("run_shell_command(rm -rf)", cfg["tools"]["exclude"])
        gate = proj / ".gemini" / "hooks" / "production-gate.py"
        self.assertIn(".gemini/hooks/production-gate.py", hook["hooks"][0]["command"])
        self.assertEqual(self.run_gate(gate, {"tool_name": "run_shell_command", "tool_input": {"command": "rm -rf /"}}).returncode, 2)
        self.assertEqual(self.run_gate(gate, {"tool_name": "run_shell_command", "tool_input": {"command": "ls"}}).returncode, 0)

    def test_existing_files_are_kept_and_sync_is_idempotent(self):
        proj = self.tmp / "p"
        (proj / ".gemini").mkdir(parents=True)
        (proj / ".gemini" / "settings.json").write_text('{"mine": true}')
        cli(self.tmp, "init", str(proj), "--tool", "cursor,gemini-cli", "--team", "starter", check=True)
        self.assertEqual(json.loads((proj / ".gemini" / "settings.json").read_text()), {"mine": True})
        snap = {f.relative_to(proj): f.read_bytes() for d in (".cursor", ".gemini") for f in (proj / d).rglob("*") if f.is_file()}
        (proj / ".cursor" / "cli.json").write_text('{"permissions": {"deny": ["Read(x)"]}}')
        snap[Path(".cursor/cli.json")] = (proj / ".cursor" / "cli.json").read_bytes()
        cli(proj, "sync", check=True)
        after = {f.relative_to(proj): f.read_bytes() for d in (".cursor", ".gemini") for f in (proj / d).rglob("*") if f.is_file()}
        for rel, data in snap.items():
            self.assertEqual(after[rel], data, str(rel))

    def test_guardrail_files_are_user_owned_not_marked_generated(self):
        repo = new_repo(self.tmp)
        cli(repo, "init", ".", "--tool", "cursor,gemini-cli", "--team", "starter", check=True)
        paths = [".cursor/hooks.json", ".cursor/cli.json", ".cursorignore", ".cursor/hooks/production-gate.py",
                 ".gemini/settings.json", ".gemini/hooks/production-gate.py"]
        r = git(repo, "check-attr", "linguist-generated", "--", *paths)
        for ln in r.out.splitlines():
            self.assertTrue(ln.endswith("unspecified"), ln)


class ArtifactLintAndMetricsTests(TempCase):
    def project(self):
        proj = new_repo(self.tmp)
        cli(proj, "init", ".", "--tool", "claude-code", "--team", "starter", check=True)
        return proj

    def test_doctor_flags_a_malformed_handoff(self):
        proj = self.project()
        work = proj / ".autocraft" / "work" / "t1"
        work.mkdir(parents=True)
        (work / "handoff-1.md").write_text("HANDOFF\nFrom: dev   To: reviewer\nStatus: pending\nSummary: x\n")
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 1)
        self.assertIn("missing field(s): Artifacts, Open items, Next", d.out)
        self.assertIn("Status must be one of", d.out)

    def test_doctor_accepts_a_complete_handoff_and_warns_on_thin_plan(self):
        proj = self.project()
        work = proj / ".autocraft" / "work" / "t1"
        work.mkdir(parents=True)
        (work / "handoff-1.md").write_text("HANDOFF\nFrom: dev   To: reviewer\nStatus: DONE (phase 1)\nSummary: x\nArtifacts: docs/missing/file.md\nOpen items: none\nNext: review\n")
        (work / "plan.md").write_text("# Plan\n## Files that change\nx\n")
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 0, d.out + d.err)
        self.assertIn("plan is missing section(s): Order of work, Risks, Proof", d.out)
        self.assertIn("listed artifact not found: docs/missing/file.md", d.out)

    def test_doctor_warns_on_a_thin_intent(self):
        proj = self.project()
        (proj / "docs" / "intent").mkdir(parents=True)
        (proj / "docs" / "intent" / "x.md").write_text("# Intent: x\n## Problem\nbad\n")
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 0)
        self.assertIn("intent is missing section(s)", d.out)
        self.assertIn("no Author/Status line", d.out)

    def test_metrics_reads_the_artifact_chain_from_git(self):
        proj = self.project()

        def commit(rel, text, when):
            f = proj / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            git(proj, "add", "-A")
            r = subprocess.run(["git", "commit", "-q", "-m", rel], cwd=str(proj), env=dict(ENV, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(r.returncode, 0, r.stderr)
        commit("docs/intent/x.md", "intent v1\n", "2026-01-01T00:00:00Z")
        commit("docs/specs/x.md", "spec v1\n", "2026-01-01T06:00:00Z")
        commit(".autocraft/work/t1/plan.md", "plan\n", "2026-01-01T08:00:00Z")
        commit("docs/specs/x.md", "spec v2\n", "2026-01-01T09:00:00Z")
        commit(".autocraft/custom/team-rules.md", "rule\n", "2026-01-01T10:00:00Z")
        (proj / ".autocraft").mkdir(exist_ok=True)
        (proj / ".autocraft" / "gate.log").write_text("t\tblock\tproduction-deploy\tx\nt\tallow\tapproval=CHG-1\ty\n")
        m = json.loads(cli(proj, "metrics", ".", "--json", check=True).out)
        self.assertEqual(m["intent_to_spec_hours"], {"count": 1, "median": 6.0})
        self.assertEqual(m["spec_commits_after_first_plan"], 1)
        self.assertEqual(m["team_rule_corrections"], 2)  # the init files land in the first commit, then one correction
        self.assertEqual(m["gate_decisions"], {"block": 1, "allow": 1})
        self.assertIn("intent -> spec", cli(proj, "metrics", ".", check=True).out)

    def test_gate_logs_decisions_and_init_ignores_the_log(self):
        proj = self.project()
        self.assertIn(".autocraft/gate.log", (proj / ".gitignore").read_text().splitlines())
        gate = proj / ".claude" / "hooks" / "production-gate.py"

        def run(cmd, **env):
            return subprocess.run([sys.executable, str(gate)], cwd=str(proj), input=json.dumps({"tool_input": {"command": cmd}}).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(ENV, **env))
        run("make deploy production")
        run("make deploy production", RELEASE_APPROVAL="CHG-7")
        log = (proj / ".autocraft" / "gate.log").read_text().splitlines()
        self.assertEqual([ln.split("\t")[1] for ln in log], ["block", "allow"])
        self.assertIn("approval=CHG-7", log[1])

    def test_eval_runner_runs_tasks_in_a_worktree_and_applies_the_threshold(self):
        proj = self.project()
        (proj / "evals").mkdir()
        (proj / "evals" / "a.json").write_text(json.dumps({"id": "a", "prompt": "make ok.txt", "checks": ["test -f ok.txt"]}))
        (proj / "evals" / "b.json").write_text(json.dumps({"id": "b", "prompt": "do nothing", "checks": ["test -f never.txt"]}))
        agent = proj / "agent.sh"
        agent.write_text('#!/bin/sh\ncase "$1" in *ok.txt*) echo hi > ok.txt;; esac\n')
        agent.chmod(0o755)
        git(proj, "add", "-A")
        subprocess.run(["git", "commit", "-q", "-m", "evals"], cwd=str(proj), env=ENV, check=True)
        runner = proj / ".autocraft" / "templates" / "evals" / "run_evals.py"
        base = dict(ENV, AUTOCRAFT_EVAL_AGENT="./agent.sh {prompt}")

        def go(rate):
            return subprocess.run([sys.executable, str(runner)], cwd=str(proj), env=dict(base, EVAL_MIN_PASS_RATE=rate), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        r = go("0.5")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(b"PASS a", r.stdout)
        self.assertIn(b"FAIL b", r.stdout)
        self.assertEqual(go("1.0").returncode, 1)
        self.assertFalse((proj / "ok.txt").exists(), "tasks must not touch the checkout")


# ---------------------------------------------------------------------------------------------- generated-file markers
class GitattributesTests(TempCase):
    def check_attr(self, repo, paths):
        r = git(repo, "check-attr", "linguist-generated", "--", *paths)
        out = {}
        for ln in r.out.splitlines():
            path, _, val = ln.rpartition(": linguist-generated: ")
            out[path] = val
        return out

    def test_fresh_init_marks_exactly_the_wholly_generated_files(self):
        repo = new_repo(self.tmp)
        r = cli(repo, "init", ".", "--tool", ALL_TOOLS, "--team", "starter")
        self.assertEqual(r.returncode, 0, r.err)
        manifest = json.loads((repo / ".autocraft" / "manifest.json").read_text())
        marked = self.check_attr(repo, sorted(manifest) + [".autocraft/framework/bin/autocraft", ".autocraft/templates/review/review-guide.md",
                                                           ".autocraft/manifest.json", ".autocraft/protocol.md"])
        self.assertTrue(manifest)
        self.assertEqual({k: v for k, v in marked.items() if v != "true"}, {})
        # files that merely CONTAIN a managed block, and user-owned files, are NOT generated
        unmarked = self.check_attr(repo, ["CLAUDE.md", "AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md", ".autocraft/config.yml",
                                          ".autocraft/custom/README.md", ".autocraft/custom/team-rules.md", ".claude/settings.json",
                                          "docs/architecture/status.md"])
        self.assertEqual({k: v for k, v in unmarked.items() if v != "unspecified"}, {})
        text = (repo / ".gitattributes").read_text()
        self.assertIn("# autocraft:begin generated (managed block - do not edit between the markers)\n", text)
        self.assertTrue(text.rstrip().endswith("# autocraft:end"))
        # a user's own agent file in a shared directory is not swallowed by the markers
        self.assertEqual(self.check_attr(repo, [".github/agents/mine.agent.md", ".cursor/rules/mine.mdc"]),
                         {".github/agents/mine.agent.md": "unspecified", ".cursor/rules/mine.mdc": "unspecified"})

    def test_existing_gitattributes_is_preserved_and_second_run_changes_nothing(self):
        repo = new_repo(self.tmp)
        (repo / ".gitattributes").write_bytes(b"*.png binary\n*.sh text eol=lf")  # no trailing newline on purpose
        cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", check=True)
        first = (repo / ".gitattributes").read_bytes()
        self.assertTrue(first.startswith(b"*.png binary\n*.sh text eol=lf\n\n# autocraft:begin"))
        mtime = (repo / ".gitattributes").stat().st_mtime_ns
        cli(repo, "sync", ".", check=True)
        self.assertEqual((repo / ".gitattributes").read_bytes(), first)
        self.assertEqual((repo / ".gitattributes").stat().st_mtime_ns, mtime, "an unchanged .gitattributes must not be rewritten")
        # lines the user adds AFTER the block survive a sync, and a hand-edited block is repaired
        text = first.decode().replace("# autocraft:end", "# autocraft:end\n*.bin -diff") .replace(".claude/agents/** linguist-generated=true\n", "")
        (repo / ".gitattributes").write_text(text)
        cli(repo, "sync", ".", check=True)
        fixed = (repo / ".gitattributes").read_text()
        self.assertIn(".claude/agents/** linguist-generated=true", fixed)
        self.assertTrue(fixed.startswith("*.png binary\n*.sh text eol=lf\n"))
        self.assertTrue(fixed.rstrip().endswith("*.bin -diff"))

    def test_opt_out(self):
        repo = new_repo(self.tmp)
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--no-gitattributes")
        self.assertEqual(r.returncode, 0, r.err)
        self.assertFalse((repo / ".gitattributes").exists())
        cli(repo, "sync", ".", check=True)
        self.assertFalse((repo / ".gitattributes").exists(), "sync must respect the stored opt-out")
        d = cli(repo, "doctor", ".")
        self.assertEqual(d.returncode, 0)
        self.assertNotIn("gitattributes", d.out)

    def test_tool_removal_drops_stale_entries(self):
        repo = new_repo(self.tmp)
        cli(repo, "init", ".", "--tool", "claude-code,cursor,gemini-cli", "--team", "starter", check=True)
        before = (repo / ".gitattributes").read_text()
        self.assertIn(".cursor/rules/role-*.mdc", before)
        self.assertIn(".gemini/commands/", before)
        cli(repo, "remove-tool", "cursor", ".", check=True)
        cli(repo, "remove-tool", "gemini-cli", ".", check=True)
        after = (repo / ".gitattributes").read_text()
        self.assertNotIn(".cursor", after)
        self.assertNotIn(".gemini", after)
        self.assertNotIn(".autocraft/roles", after)
        self.assertIn(".claude/agents/**", after)
        self.assertEqual(cli(repo, "doctor", ".").returncode, 0)

    def test_doctor_warns_when_block_missing_or_stale(self):
        repo = new_repo(self.tmp)
        cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", check=True)
        ok = cli(repo, "doctor", ".")
        self.assertNotIn("warning", ok.out)
        (repo / ".gitattributes").unlink()
        d = cli(repo, "doctor", ".")
        self.assertIn("warning: no autocraft block in .gitattributes", d.out)
        self.assertEqual(d.returncode, 0, "a warning must not fail doctor")
        cli(repo, "sync", ".", check=True)
        (repo / ".gitattributes").write_text((repo / ".gitattributes").read_text().replace("# autocraft:end", ".old/** linguist-generated=true\n# autocraft:end"))
        d = cli(repo, "doctor", ".")
        self.assertIn("block is stale", d.out)
        cli(repo, "sync", ".", check=True)
        self.assertNotIn("warning", cli(repo, "doctor", ".").out)

    def test_conflicting_user_rule_is_reported_with_the_winner(self):
        repo = new_repo(self.tmp)
        (repo / ".gitattributes").write_text(".claude/agents/** -linguist-generated\n*.png binary\n")
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter")
        self.assertEqual(r.returncode, 0, r.err)
        self.assertIn("conflicts with autocraft's entry '.claude/agents/**'", r.out)
        self.assertIn("autocraft's block wins", r.out)
        d = cli(repo, "doctor", ".")
        self.assertIn("warning: .gitattributes line 1", d.out)
        self.assertEqual(d.returncode, 0)
        # the user's rule AFTER the block wins instead, and the warning says so
        text = (repo / ".gitattributes").read_text().replace(".claude/agents/** -linguist-generated\n", "")
        (repo / ".gitattributes").write_text(text + "linguist-generated=false\n".replace("linguist", ".claude/skills/** linguist", 1))
        r = cli(repo, "sync", ".")
        self.assertIn("your rule wins", r.out)
        clean = new_repo(self.tmp / "other")
        r = cli(clean, "init", ".", "--tool", "claude-code", "--team", "starter")
        self.assertNotIn("conflicts", r.out)

    def test_doctor_rejects_bad_review_settings(self):
        repo = new_repo(self.tmp)
        cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", check=True)
        cfg = repo / ".autocraft" / "config.yml"
        for bad, msg in (("review_guide: sometimes", "review_guide"), ("human_review: maybe", "human_review"),
                         ("review_guide_min_files: many", "review_guide_min_files")):
            key = bad.split(":")[0]
            original = cfg.read_text()
            cfg.write_text(re.sub(rf"^{key}:.*$", bad, original, flags=re.M))
            d = cli(repo, "doctor", ".")
            self.assertEqual(d.returncode, 1, bad)
            self.assertIn("PROBLEM", d.out)
            self.assertIn(msg, d.out)
            cfg.write_text(original)
        self.assertIn("human_review: optional", cfg.read_text())
        self.assertIn("review_guide_min_product_lines: 1500", cfg.read_text())


# ---------------------------------------------------------------------------------------------- the install commit
class InstallCommitTests(TempCase):
    def owned_only(self, repo, rev="HEAD"):
        names = git(repo, "show", "--name-only", "--format=", rev).out.split("\n")
        return [n for n in names if n]

    def test_init_commit_in_repo_without_commits_leaves_user_changes_alone(self):
        repo = new_repo(self.tmp)
        write(repo, "s.txt", "staged by the user\n")
        git(repo, "add", "s.txt")
        write(repo, "wip.txt", "untracked\n")
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertEqual(git(repo, "rev-list", "--count", "HEAD").out.strip(), "1")
        self.assertEqual(git(repo, "log", "-1", "--format=%s").out.strip(), "chore(autocraft): install agent team (generated files)")
        files = self.owned_only(repo)
        self.assertIn(".autocraft/config.yml", files)
        self.assertIn(".gitattributes", files)
        self.assertIn("CLAUDE.md", files)
        self.assertIn(".autocraft/custom/team-rules.md", files)
        self.assertTrue(any(f.startswith(".claude/agents/") for f in files))
        self.assertNotIn("s.txt", files)
        self.assertNotIn("wip.txt", files)
        self.assertEqual(git(repo, "diff", "--cached", "--name-only").out.split(), ["s.txt"], "the user's staged file must stay staged")
        self.assertIn("?? wip.txt", git(repo, "status", "--short").out)
        self.assertNotIn("autocraft", git(repo, "status", "--short").out.replace("autocraft-test", ""), "everything of autocraft is committed")

    def test_commit_with_history_keeps_unstaged_and_staged_changes_exactly(self):
        repo = new_repo(self.tmp)
        write(repo, "app.py", "print(1)\n")
        write(repo, "notes.md", "n\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "first")
        write(repo, "app.py", "print(2)\n")  # unstaged edit
        write(repo, "notes.md", "n2\n")
        git(repo, "add", "notes.md")  # staged edit
        before = git(repo, "status", "--porcelain").out
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertEqual(git(repo, "rev-list", "--count", "HEAD").out.strip(), "2")
        self.assertEqual(set(self.owned_only(repo)) & {"app.py", "notes.md"}, set())
        after = [ln for ln in git(repo, "status", "--porcelain").out.splitlines()]
        self.assertEqual(after, before.splitlines())  # only the user's two entries remain, byte for byte
        self.assertEqual((repo / "app.py").read_text(), "print(2)\n")
        # a second sync with nothing new refuses with a clear message and exit code != 0
        r = cli(repo, "sync", ".", "--commit")
        self.assertEqual(r.returncode, 0, "re-running on an up-to-date repository is not an error")
        self.assertIn("nothing to commit", r.out + r.err)
        self.assertEqual(git(repo, "rev-list", "--count", "HEAD").out.strip(), "2")
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertIn("nothing to commit", r.out)

    def test_sync_commit_message_and_scope(self):
        repo = new_repo(self.tmp)
        cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit", check=True)
        cli(repo, "add-role", "qa-engineer", ".", check=True)  # changes the generated files
        write(repo, ".autocraft/custom/team-rules.md", "my own rule\n")  # user-owned: must NOT be swept into the commit
        write(repo, "src.py", "x = 1\n")
        r = cli(repo, "sync", ".", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertEqual(git(repo, "log", "-1", "--format=%s").out.strip(), "chore(autocraft): sync agent team (generated files)")
        files = self.owned_only(repo)
        self.assertIn(".claude/agents/qa-engineer.md", files)
        self.assertNotIn("src.py", files)
        self.assertNotIn(".autocraft/custom/team-rules.md", files)

    def test_refuses_outside_a_git_work_tree_and_writes_nothing(self):
        r = cli(self.tmp, "init", "proj", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("git work tree", r.out + r.err)
        self.assertFalse((self.tmp / "proj").exists(), "nothing may be created when --commit cannot work")

    def test_failing_hook_is_honoured_and_nothing_is_left_staged(self):
        repo = new_repo(self.tmp)
        write(repo, "keep.txt", "k\n")
        git(repo, "add", "keep.txt")
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho HOOK-SAYS-NO >&2\nexit 1\n")
        hook.chmod(0o755)
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("HOOK-SAYS-NO", r.err + r.out, "git's own message must be shown")
        self.assertEqual(git(repo, "diff", "--cached", "--name-only").out.split(), ["keep.txt"], "autocraft must unstage what it staged")
        self.assertNotEqual(git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode, 0, "no commit may exist")
        self.assertTrue((repo / ".autocraft" / "config.yml").exists(), "the files stay on disk")

    def test_rewriting_pre_commit_hook(self):
        repo = new_repo(self.tmp)
        write(repo, "base.txt", "b\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        write(repo, "s.txt", "staged by the user\n")
        git(repo, "add", "s.txt")
        write(repo, "wip.txt", "mine\n")
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\n# a formatter: rewrites an autocraft file and re-adds it\necho '' >> CLAUDE.md\ngit add CLAUDE.md\n")
        hook.chmod(0o755)
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertEqual(git(repo, "rev-list", "--count", "HEAD").out.strip(), "2")
        self.assertEqual(git(repo, "diff", "--cached", "--name-only").out.split(), ["s.txt"], "only the user's own staged file may remain staged")
        self.assertNotIn("s.txt", self.owned_only(repo))
        self.assertEqual((repo / "wip.txt").read_text(), "mine\n")
        left = git(repo, "status", "--short", "--", ".autocraft", ".claude", "CLAUDE.md", ".gitattributes").out
        self.assertEqual(left.strip(), "", "the hook's rewrite of an owned file is part of the commit, not left behind")

    def test_linked_worktree_and_detached_head(self):
        repo = new_repo(self.tmp / "main")
        write(repo, "a.txt", "a\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "first")
        wt = self.tmp / "wt"
        git(repo, "worktree", "add", "-q", "-b", "wtb", str(wt))
        r = cli(wt, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertIn("on branch wtb", r.out)
        self.assertEqual(git(repo, "rev-list", "--count", "main").out.strip(), "1", "the other work tree's branch is untouched")
        self.assertEqual(git(repo, "rev-list", "--count", "wtb").out.strip(), "2")
        self.assertFalse((repo / ".autocraft").exists())
        git(wt, "checkout", "-q", "--detach")
        cli(wt, "add-role", "qa-engineer", ".", check=True)
        r = cli(wt, "sync", ".", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertIn("detached HEAD", r.out)

    def test_submodule_and_subdirectory_projects(self):
        sub = new_repo(self.tmp / "subsrc")
        write(sub, "lib.txt", "x\n")
        git(sub, "add", "-A")
        git(sub, "commit", "-q", "-m", "sub first")
        parent = new_repo(self.tmp / "parent")
        write(parent, "p.txt", "p\n")
        git(parent, "add", "-A")
        git(parent, "commit", "-q", "-m", "parent first")
        git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", "file://" + str(sub), "libs")
        git(parent, "commit", "-q", "-m", "add submodule")
        git(parent / "libs", "config", "user.email", "t@t")
        git(parent / "libs", "config", "user.name", "t")
        r = cli(parent, "init", "libs", "--tool", "claude-code", "--team", "starter", "--commit")  # DIR is the submodule's root
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertEqual(git(parent / "libs", "rev-list", "--count", "HEAD").out.strip(), "2")
        self.assertEqual(git(parent, "rev-list", "--count", "HEAD").out.strip(), "2", "the superproject gets no commit")
        self.assertIn("libs", git(parent, "status", "--short").out)  # it only sees the submodule moved
        # a project in a plain sub-directory: paths are relative to it, nothing outside it is touched
        r = cli(parent, "init", "apps/web", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        files = self.owned_only(parent)
        self.assertTrue(files and all(f.startswith("apps/web/") for f in files), files)

    def test_user_edited_gitattributes_is_not_committed_for_them(self):
        repo = new_repo(self.tmp)
        write(repo, ".gitattributes", "*.png binary\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        write(repo, ".gitattributes", "*.png binary\n*.jpg binary\n")  # uncommitted user edit outside the block
        r = cli(repo, "init", ".", "--tool", "claude-code", "--team", "starter", "--commit")
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertNotIn(".gitattributes", self.owned_only(repo))
        self.assertIn("left .gitattributes out of the commit", r.out)
        self.assertIn(" M .gitattributes", git(repo, "status", "--short").out)


# ---------------------------------------------------------------------------------------------- review-map
FEATURE_FILES = {  # path -> added lines in the feature commit (see expected totals in the tests)
    "src/alpha.py": 50, "src/beta.py": 30, "src/gamma.py": 40, "scripts/run": 5, "src/café util.py": 7,
    "tests/test_alpha.py": 20, "tests/test_beta.py": 10, "tests/test_misc.py": 15,
    "docs/guide.md": 8, "pyproject.toml": 6, ".github/workflows/ci.yml": 4, "requirements.txt": 2,
    "package-lock.json": 30, "dist/bundle.min.js": 7, "gen/out.py": 12, "vendor/x.py": 5,
}


def build_review_repo(base):
    """main: core.py, README, old_name.py(20), dead.py(6), two files called dup.py;  feature: see FEATURE_FILES + binary + rename + delete"""
    repo = new_repo(base)
    write(repo, "src/core.py", lines(10))
    write(repo, "README.md", "a\nb\nc\n")
    write(repo, "src/old_name.py", lines(20))
    write(repo, "src/dead.py", lines(6))
    write(repo, "pkg1/dup.py", "x = 1\n")
    write(repo, "pkg2/dup.py", "x = 2\n")
    write(repo, "vendor/lib/deleted.py", lines(8))  # exists only under vendor/: a guide citing lib/deleted.py must NOT resolve to it
    write(repo, "src/test_helpers/h.py", "def helper_h():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "feature")
    for rel, n in FEATURE_FILES.items():
        write(repo, rel, lines(n, rel))  # distinct contents, or git would pair them with the deleted files as renames
    write(repo, "src/alpha.py", "".join(["x = 1\n", "y = 2\n", "def helper(x):\n", "class Alpha:\n", "LIMIT = 3\n"]) + lines(45))
    write(repo, "src/beta.py", lines(28) + "# TODO frobnicate\nnote = \"def string_sym\"\n")
    write(repo, "tests/test_misc.py", "import gamma\n" + "gamma.run()\n" + lines(13))  # mentions 'gamma' twice: pairs with src/gamma.py
    write(repo, ".gitattributes", "gen/** linguist-generated=true\n")
    write(repo, "assets/logo.png", b"\x89PNG\0\0\0binary\xff\xfe" * 20)
    write(repo, "README.md", "a\nb\nX\nY\n")  # +2 -1
    git(repo, "mv", "src/old_name.py", "src/renamed.py")
    text = lines(20).replace("line 5\n", "line five\n")
    write(repo, "src/renamed.py", text)
    git(repo, "rm", "-q", "src/dead.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feature")
    return repo


class RepoBase(TempCase):
    @classmethod
    def setUpClass(cls):
        cls._shared = tempfile.mkdtemp(prefix="autocraft-rm-")
        cls.repo = build_review_repo(Path(cls._shared) / "repo with spaces ünï")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._shared, True)

    def rm(self, *args, repo=None):
        return cli(repo or self.repo, "review-map", *args)

    def with_config(self, text, *args, as_json=True):
        """run review-map with a (temporary, untracked) .autocraft/config.yml in the shared repo"""
        cfg = self.repo / ".autocraft" / "config.yml"
        write(self.repo, ".autocraft/config.yml", "default_branch: main\n" + text)
        try:
            r = self.rm(*(("--json",) if as_json else ()), *args)
        finally:
            shutil.rmtree(self.repo / ".autocraft")
        return json.loads(r.out) if as_json and r.returncode == 0 else r

    def data(self, *args):
        r = self.rm("--json", *args)
        self.assertEqual(r.returncode, 0, r.err)
        return json.loads(r.out)

    # --- slices and the split script
    # --- verify-guide
    def guide(self, text):
        p = self.tmp / "guide.md"
        p.write_text(text, encoding="utf-8")
        return str(p)

    # --- verify-guide strictness (review round 1)
    def vg(self, text, *args):
        r = self.rm("--verify-guide", self.guide(text), "--json", *args)
        self.assertIn(r.returncode, (0, 1), r.err)
        d = json.loads(r.out)
        return r.returncode, {x["ref"]: x for x in d["references"]}, d["summary"]


class ReviewMapTests(RepoBase):
    def test_exact_counts_per_class_and_json_shape(self):
        d = self.data()
        c = d["classes"]
        self.assertEqual({k: (v["files"], v["added"], v["deleted"]) for k, v in c.items()}, {
            "generated": (4, 54, 0), "tests": (3, 45, 0), "docs": (2, 10, 1), "ci_config": (4, 13, 0),
            "product": (7, 133, 7), "other": (1, 0, 0)})
        self.assertEqual(d["totals"], {"files": 21, "added": 255, "deleted": 8})
        for key in ("base", "head", "merge_base", "classes", "product_top", "files", "summary", "warnings", "guide_recommended",
                    "guide_reason", "split_recommended", "split_reason", "thresholds"):
            self.assertIn(key, d)
        self.assertEqual(d["classes"]["product"]["pct_files"], round(100 * 7 / 21, 1))
        self.assertEqual(d["product_top"][0], {"path": "src/alpha.py", "added": 50, "deleted": 0})
        self.assertTrue(d["summary"].startswith("21 files / 255 added: 7 product files (133 lines)"), d["summary"])
        by_path = {f["path"]: f for f in d["files"]}
        ren = by_path["src/renamed.py"]
        self.assertEqual((ren["old_path"], ren["status"], ren["added"], ren["deleted"], ren["class"]), ("src/old_name.py", "R", 1, 1, "product"))
        self.assertEqual(by_path["assets/logo.png"]["binary"], True)
        self.assertEqual(by_path["assets/logo.png"]["class"], "other")
        self.assertEqual(by_path["src/dead.py"]["status"], "D")
        self.assertEqual(by_path["src/café util.py"]["class"], "product")  # unicode and spaces survive
        self.assertEqual(by_path["gen/out.py"]["class"], "generated")  # via the repository's own linguist-generated entry
        self.assertEqual(by_path["scripts/run"]["class"], "product")  # extension-less script
        self.assertEqual(by_path["requirements.txt"]["class"], "ci_config")
        self.assertEqual(by_path["tests/test_misc.py"]["class"], "tests")

    def test_text_output_has_table_summary_top_list_and_generated_warning(self):
        r = self.rm("--top", "2")
        self.assertEqual(r.returncode, 0, r.err)
        self.assertIn("generated", r.out)
        self.assertRegex(r.out, r"product\s+7\s+133\s+7")
        self.assertIn("top 2 of 7", r.out)
        self.assertIn("21 files / 255 added: 7 product files (133 lines)", r.out)
        self.assertNotIn("% of changed files", r.out)  # 4/21 generated is under the 30% warning threshold
        out = self.rm("--json", "--base", "main").out
        self.assertEqual(json.loads(out)["warnings"], [])

    def test_generated_share_warning_and_extra_globs(self):
        if True:
            d = self.with_config("review_map_extra_generated: [src/**]\nreview_map_extra_tests: [scripts/**]\n")
            self.assertEqual(d["classes"]["generated"]["files"], 4 + 6)  # + alpha, beta, gamma, café util, renamed, dead.py (all under src/)
            self.assertEqual(d["classes"]["tests"]["files"], 4)  # + scripts/run
            self.assertEqual(d["classes"]["product"]["files"], 0)
            self.assertEqual(len(d["warnings"]), 1)  # 10 of 21 files are generated: over the 30% line
            self.assertIn("are generated", d["warnings"][0])
            r = self.with_config("review_map_extra_generated: [src/**]\n", as_json=False)
            self.assertIn("warning: 10 of 21 changed files", r.out)

    def test_empty_diff_and_errors(self):
        r = self.rm("--head", "main")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no changes", r.out)
        d = json.loads(self.rm("--head", "main", "--json").out)
        self.assertEqual(d["totals"], {"files": 0, "added": 0, "deleted": 0})
        self.assertEqual(d["files"], [])
        r = self.rm("--base", "no-such-ref")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no-such-ref", r.err)
        self.assertEqual(self.rm("--head", "nope").returncode, 2)
        with tempfile.TemporaryDirectory() as td:
            r = cli(td, "review-map")
            self.assertEqual(r.returncode, 2)
            self.assertIn("not inside a git work tree", r.err)
            repo = new_repo(Path(td) / "trunk")  # no main / origin/main and no commits
            write(repo, "a.py", "1\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "x")
            git(repo, "branch", "-m", "trunk")
            r = cli(repo, "review-map")
            self.assertEqual(r.returncode, 2)
            self.assertIn("neither origin/main nor main", r.err)
            self.assertEqual(cli(repo, "review-map", "--base", "HEAD").returncode, 0)

    def test_dir_argument_works_from_anywhere(self):
        r = cli(self.repo.parent, "review-map", str(self.repo), "--json")
        self.assertEqual(r.returncode, 0, r.err)
        self.assertEqual(json.loads(r.out)["totals"]["files"], 21)

    def test_shallow_clone_gives_clear_message(self):
        with tempfile.TemporaryDirectory() as td:
            clone = Path(td) / "shallow"
            git(td, "clone", "-q", "--depth", "1", "--no-single-branch", "file://" + str(self.repo), str(clone))
            git(clone, "checkout", "-q", "feature")
            r = cli(clone, "review-map")
            self.assertEqual(r.returncode, 2, r.out + r.err)
            self.assertIn("shallow", r.err)
            self.assertIn("--unshallow", r.err)

    def test_guide_recommendation_follows_config(self):
        with_cfg = self.with_config

        d = with_cfg("")
        self.assertFalse(d["guide_recommended"])
        self.assertIn("below the thresholds", d["guide_reason"])
        self.assertFalse(d["split_recommended"])
        d = with_cfg("review_guide: always\n")
        self.assertEqual((d["guide_recommended"], d["guide_reason"]), (True, "review_guide=always"))
        d = with_cfg("review_guide: never\nreview_guide_min_files: 1\nhuman_review: required\n")
        self.assertEqual((d["guide_recommended"], d["guide_reason"]), (False, "review_guide=never"))
        d = with_cfg("review_guide_min_files: 20\n")
        self.assertTrue(d["guide_recommended"])
        self.assertIn("21 files changed > review_guide_min_files (20)", d["guide_reason"])
        self.assertFalse(d["split_recommended"])
        d = with_cfg("review_guide_min_files: 10\n")
        self.assertTrue(d["split_recommended"])  # 21 > 2 x 10
        d = with_cfg("review_guide_min_product_lines: 100\n")
        self.assertTrue(d["guide_recommended"])
        self.assertIn("133 product lines added > review_guide_min_product_lines (100)", d["guide_reason"])
        d = with_cfg("human_review: required\n")
        self.assertEqual((d["guide_recommended"], d["guide_reason"]), (True, "human_review=required"))
        r = self.with_config("review_guide: sometimes\n", as_json=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("review_guide", r.err)

    def test_slices_respect_target_and_keep_tests_with_their_module(self):
        d = self.data("--slices", "--target-lines", "100")
        s = d["slices"]
        self.assertEqual(s["bootstrap"]["files"], 4)
        self.assertEqual(s["bootstrap"]["added"], 54)
        seen = []
        for sl in s["slices"]:
            self.assertLessEqual(sl["added"], 100, sl)
            self.assertFalse(sl["oversize"])
            seen += sl["paths"]
        seen += s["bootstrap"]["paths"]
        self.assertEqual(sorted(seen), sorted(f["path"] for f in d["files"]), "every changed file lands in exactly one slice")
        from collections import Counter
        self.assertEqual(set(Counter(seen).values()), {1}, "no file appears in two slices")
        non_generated = [f["path"] for f in d["files"] if f["class"] != "generated"]
        in_slices = [p for sl in s["slices"] for p in sl["paths"]]
        self.assertEqual(sorted(in_slices), sorted(non_generated), "each non-generated file is in exactly one (non-bootstrap) slice")
        where = {p: sl["n"] for sl in s["slices"] for p in sl["paths"]}
        self.assertEqual(where["tests/test_alpha.py"], where["src/alpha.py"])
        self.assertEqual(where["tests/test_beta.py"], where["src/beta.py"])
        self.assertEqual(where["tests/test_misc.py"], where["src/gamma.py"], "a test with no same-stem file goes with the module it mentions")
        self.assertGreaterEqual(len(s["slices"]), 3)
        last = s["slices"][-1]["paths"]
        self.assertIn("docs/guide.md", last)  # docs/config leftovers go last
        self.assertIn("requirements.txt", last)
        text = self.rm("--slices", "--target-lines", "100").out
        self.assertIn("PROPOSED SPLIT", text)
        self.assertIn("NOT dependency-aware", text)
        self.assertIn("bootstrap (generated)", text)
        big = self.data("--slices", "--target-lines", "100000")["slices"]["slices"]
        self.assertEqual(len(big), 1)
        tiny = self.data("--slices", "--target-lines", "10")["slices"]["slices"]
        self.assertTrue(any(sl["oversize"] for sl in tiny), "an indivisible module+tests group bigger than the target is flagged")

    def test_split_script_mentions_every_non_generated_file_once_and_reproduces_head(self):
        d = self.data()
        r = self.rm("--emit-split-script", "--target-lines", "100")
        self.assertEqual(r.returncode, 0, r.err)
        script = r.out
        self.assertIn("NEVER RUN", script)
        import shlex
        checked, removed = [], []
        mode = None
        for ln in script.splitlines():
            if ln.startswith("git checkout \"$HEAD\" --"):
                mode = checked
            elif ln.startswith("git rm "):
                mode = removed
            elif ln.startswith("  ") and mode is not None:
                mode.append(shlex.split(ln.strip().rstrip("\\"))[0])
                if not ln.rstrip().endswith("\\"):
                    mode = None
            else:
                mode = None
        non_generated = [f for f in d["files"] if f["class"] != "generated" and f["status"] != "D"]
        self.assertEqual(sorted(p for p in checked if not p.startswith(("dist/", "vendor/", "gen/", "package-lock"))), sorted(f["path"] for f in non_generated))
        self.assertEqual(sorted(removed), ["src/dead.py", "src/old_name.py"])
        for f in d["files"]:
            if f["status"] != "D":
                self.assertEqual(checked.count(f["path"]), 1, f["path"])  # every file (generated ones in the bootstrap branch) exactly once
        self.assertIn("slice-0-bootstrap", script)
        self.assertIn("# git push -u origin", script)
        # running it in a COPY rebuilds exactly head, branch by branch
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "copy"
            shutil.copytree(self.repo, repo)
            (Path(td) / "split.sh").write_text(script)
            res = sh(["bash", str(Path(td) / "split.sh")], repo)
            self.assertEqual(res.out.strip(), "", res.out + res.err)
            branches = git(repo, "branch", "--format=%(refname:short)").out.split()
            n = len(self.data("--slices", "--target-lines", "100")["slices"]["slices"])
            self.assertIn(f"slice-{n}", branches)
            self.assertEqual(git(repo, "diff", "--stat", f"slice-{n}", "feature").out.strip(), "")
            self.assertEqual(git(repo, "merge-base", "--is-ancestor", "slice-0-bootstrap", "slice-1", check=False).returncode, 0)

    def test_test_directories_count_as_tests(self):
        mod = runpy.run_path(CLI, run_name="x")
        rules = {"manifest": set(), "generated": [], "tests": list(mod["RM_TESTS"])}
        cls = lambda path: mod["rm_class"](path, False, rules)
        for path in ("src/test_helpers/h.py", "testing/util.py", "fixtures/a.json", "app/testdata/x.csv", "web/__fixtures__/m.js", "test_utils.py"):
            self.assertEqual(cls(path), "tests", path)
        self.assertEqual(cls("data/sample.json"), "ci_config")  # documented: JSON fixtures outside test dirs stay config
        self.assertEqual(cls("src/contest.py"), "product")

    def test_output_piped_to_a_closed_reader_is_quiet(self):
        rfd, wfd = os.pipe()
        os.close(rfd)  # the reader (think `| head`) is already gone
        r = subprocess.run([sys.executable, CLI, "review-map", str(self.repo), "--json"], stdout=wfd, stderr=subprocess.PIPE, env=ENV)
        os.close(wfd)
        self.assertEqual(r.stderr.decode(), "")

    def test_shallow_base_not_a_commit_gets_the_deepen_hint(self):
        with tempfile.TemporaryDirectory() as td:
            clone = Path(td) / "shallow"
            git(td, "clone", "-q", "--depth", "1", "--no-single-branch", "file://" + str(self.repo), str(clone))
            git(clone, "checkout", "-q", "feature")
            r = cli(clone, "review-map", "--base", "HEAD~3")
            self.assertEqual(r.returncode, 2)
            self.assertIn("shallow", r.err)
            self.assertIn("--unshallow", r.err)
            r = cli(self.repo, "review-map", "--base", "HEAD~30")  # not shallow: no hint, still a clear error
            self.assertEqual(r.returncode, 2)
            self.assertNotIn("shallow", r.err)

    def test_review_map_never_writes_to_the_repository(self):
        before = git(self.repo, "status", "--porcelain", "--ignored").out
        mtimes = sorted((p.name, p.stat().st_mtime_ns) for p in (self.repo / ".git").iterdir() if p.is_file())
        self.rm("--slices")
        self.rm("--emit-split-script")
        self.rm("--verify-guide", self.guide("src/alpha.py:1\n"))
        self.assertEqual(git(self.repo, "status", "--porcelain", "--ignored").out, before)
        self.assertEqual(sorted((p.name, p.stat().st_mtime_ns) for p in (self.repo / ".git").iterdir() if p.is_file()), mtimes)


class VerifyGuideTests(RepoBase):
    def test_verify_guide_good(self):
        g = self.guide("""# Guide
Entry points: `src/alpha.py`, src/alpha.py:10 and src/alpha.py:5-20 (the helper is src/alpha.py:helper).

| Property | Enforced in |
| - | - |
| P1 | `Alpha` (src/alpha.py:Alpha), LIMIT in src/alpha.py:LIMIT and gamma.py:12 |
| P2 | beta.py (unique bare name) |

```
this is a fenced block: nope/missing.py:999 and src/alpha.py:nonexistent_symbol are ignored
```
~~~
tilde fence src/also_missing.py:1
~~~
Times like 12:30 and example.com:443 are not references.
""")
        r = self.rm("--verify-guide", g)
        self.assertEqual(r.returncode, 0, r.out + r.err)
        self.assertIn("0 STALE", r.out)
        self.assertIn("src/gamma.py", r.out)  # unique suffix match resolved
        self.assertIn("ok (resolved by suffix -> src/gamma.py)", r.out)
        self.assertIn("checked ", r.out)
        d = json.loads(self.rm("--verify-guide", g, "--json").out)
        st = {x["ref"]: x for x in d["references"]}
        self.assertEqual(st["src/alpha.py:helper"]["detail"], "defined")
        self.assertEqual(st["src/alpha.py:Alpha"]["status"], "ok")
        self.assertEqual(st["src/alpha.py:LIMIT"]["status"], "ok")
        self.assertEqual(st["gamma.py:12"]["status"], "ok (resolved by suffix -> src/gamma.py)")
        self.assertEqual(d["summary"]["stale"], 0)
        self.assertNotIn("nope/missing.py:999", st)
        self.assertNotIn("src/also_missing.py:1", st)

    def test_verify_guide_flags_stale_references(self):
        g = self.guide("""See src/missing.py:3 and src/alpha.py:51 and src/alpha.py:nonexistent_symbol and `docs/gone.md`.
Also `src/alpha.py` (fine) and src/alpha.py:40-60 (range ends past line 50) and src/alpha.py:Helper (wrong case) and dup.py:1.
""")
        r = self.rm("--verify-guide", g)
        self.assertEqual(r.returncode, 1, r.out)
        d = json.loads(self.rm("--verify-guide", g, "--json").out)
        by = {x["ref"]: x for x in d["references"]}
        self.assertEqual(by["src/missing.py:3"]["status"], "STALE")
        self.assertIn("not found", by["src/missing.py:3"]["detail"])
        self.assertEqual(by["src/alpha.py:51"]["status"], "STALE")
        self.assertIn("50 lines", by["src/alpha.py:51"]["detail"])
        self.assertEqual(by["src/alpha.py:nonexistent_symbol"]["status"], "STALE")
        self.assertEqual(by["docs/gone.md"]["status"], "STALE")
        self.assertEqual(by["src/alpha.py"]["status"], "ok")
        self.assertEqual(by["src/alpha.py:40-60"]["status"], "STALE")
        self.assertEqual(by["src/alpha.py:Helper"]["status"], "STALE")  # symbol match is case-sensitive
        self.assertEqual(by["dup.py:1"]["status"], "AMBIGUOUS")  # pkg1/dup.py and pkg2/dup.py
        self.assertIn("pkg1/dup.py", by["dup.py:1"]["detail"])
        self.assertEqual(d["summary"]["stale"], 6)
        self.assertEqual(d["summary"]["ambiguous"], 1)

    def test_verify_guide_ambiguous_fails_and_missing_guide_is_usage_error(self):
        g = self.guide("Look at dup.py:1 please.\n")
        r = self.rm("--verify-guide", g)
        self.assertEqual(r.returncode, 1)
        self.assertIn("AMBIGUOUS", r.out)
        r = self.rm("--verify-guide", str(self.tmp / "nope.md"))
        self.assertEqual(r.returncode, 2)

    def test_verify_guide_dir_paths_never_resolve_by_suffix(self):
        rc, by, _ = self.vg("Cited: lib/deleted.py and lib/deleted.py:4 and deleted.py:1 and h.py:1 and ./src/alpha.py and src\\alpha.py:5.\n")
        self.assertEqual(rc, 1)
        self.assertEqual(by["lib/deleted.py"]["status"], "STALE")  # only vendor/lib/deleted.py exists
        self.assertEqual(by["lib/deleted.py:4"]["status"], "STALE")
        # a bare file name may resolve by suffix, but never silently
        self.assertEqual(by["deleted.py:1"]["status"], "ok (resolved by suffix -> vendor/lib/deleted.py)")
        self.assertEqual(by["h.py:1"]["status"], "ok (resolved by suffix -> src/test_helpers/h.py)")
        self.assertEqual(by["./src/alpha.py"]["status"], "ok")  # './' stripped
        self.assertEqual(by["src/alpha.py:5"]["status"], "ok")  # backslashes normalised (not mis-parsed as alpha.py:5)

    def test_verify_guide_symbol_must_be_defined_not_just_mentioned(self):
        g = "In src/beta.py:frobnicate (comment only) and src/beta.py:string_sym (inside a string) and src/alpha.py:helper (real)."
        rc, by, summ = self.vg(g)
        self.assertEqual(rc, 1)
        self.assertEqual(by["src/beta.py:frobnicate"]["status"], "NOT DEFINED")
        self.assertEqual(by["src/beta.py:string_sym"]["status"], "NOT DEFINED")
        self.assertEqual(by["src/alpha.py:helper"]["status"], "ok")
        self.assertEqual(summ["not_defined"], 2)
        rc, by, summ = self.vg(g, "--allow-mentioned")
        self.assertEqual(rc, 0)
        self.assertEqual(by["src/beta.py:frobnicate"]["status"], "mentioned (allowed)")
        self.assertEqual(summ["mentioned_allowed"], 2)

    def test_symbol_definition_patterns(self):
        state = runpy.run_path(CLI, run_name="x")["gv_symbol_state"]
        defined = [("def run():\n  pass\n", "run", "py"), ("class Foo:\n  pass\n", "Foo", "py"), ("async def go(x):\n  pass\n", "go", "py"),
                   ("MAX_N = 3\n", "MAX_N", "py"), ("MAX_N: int = 3\n", "MAX_N", "py"), ("class A:\n    def method(self):\n        pass\n", "A.method", "py"),
                   ("name: build\njobs:\n  test:\n", "jobs", "yml"), ("build() {\n  echo\n}\n", "build", "sh"), ("function deploy {\n}\n", "deploy", "sh"),
                   ("func (s *Server) Handle(w int) {}\n", "Handle", "go"), ("x := 1\n", "x", "go"), ("type Config struct {\n}\n", "Config", "go"),
                   ("pub fn run() {}\n", "run", "rs"), ("impl Foo {\n}\n", "Foo", "rs"), ("export const API = 1;\n", "API", "ts"),
                   ("export interface Opts {}\n", "Opts", "ts"), ("export default function main() {}\n", "main", "js"),
                   ("# Design\n## The Cache layer\n", "Cache", "md"), ("  public static void main(String[] a) {\n", "main", "java")]
        for text, sym, ext in defined:
            self.assertEqual(state(text, sym, ext), "defined", (text, sym))
        not_defined = [("# def hidden():\n", "hidden", "py"), ("// func Hidden() {}\n", "Hidden", "go"), ("x = \"class Baz\"\n", "Baz", "py"),
                       ("y = call(Qux)\n", "Qux", "py"), ("def Run():\n  pass\n", "run", "py"), ("print(\"def s\")  # def t\n", "t", "py"),
                       ("/* function inBlock() {} */\n", "inBlock", "js"), ("-- func in_sql\n", "in_sql", "sql")]
        for text, sym, ext in not_defined:
            self.assertEqual(state(text, sym, ext), "mentioned" if text.lower().count(sym.lower()) and sym in text else "absent", (text, sym))
        self.assertEqual(state("def Run():\n", "run", "py"), "absent")  # case-sensitive

    def test_verify_guide_declared_runtime_references(self):
        g = """Same line: `.claude/engram_learned.md` is written at runtime <!-- verify-guide: runtime -->
<!-- verify-guide: ignore -->
Previous line marker covers `runtime/cache.json`.
But not `docs/gone.md` on the line after that.
Config glob: `out/report.json` and `out/deep/x.json`, while `src/alpha.py:1` is checked normally.
"""
        r = self.with_config("verify_guide_ignore: [out/**]\n", "--verify-guide", self.guide(g), "--json", as_json=False)
        self.assertEqual(r.returncode, 1)
        d = json.loads(r.out)
        by = {x["ref"]: x for x in d["references"]}
        for ref in (".claude/engram_learned.md", "runtime/cache.json", "out/report.json", "out/deep/x.json"):
            self.assertEqual(by[ref]["status"], "declared (runtime)", ref)
        self.assertEqual(by["docs/gone.md"]["status"], "STALE")  # the marker covers only its own and the next line
        self.assertEqual(d["summary"]["declared"], 4)
        self.assertEqual(d["summary"]["stale"], 1)
        ok = self.with_config("verify_guide_ignore: [out/**]\n", "--verify-guide", self.guide(g.replace("But not `docs/gone.md` on the line after that.\n", "")),
                              as_json=False)
        self.assertEqual(ok.returncode, 0, ok.out)
        self.assertIn("declared (runtime)", ok.out)
        self.assertIn("4 declared (runtime)", ok.out)
        self.assertIn("(4 declared)", ok.out)

    def test_verify_guide_no_silent_skips_and_footer(self):
        g = """[broken](lib/nofile.py) and [good](src/alpha.py) and [web](https://example.com/x/y.py) and [here](#anchor) and [m](mailto:a@b.c)
GitHub style: src/alpha.py#L3 and src/alpha.py#L3-L9 and src/alpha.py#L60 and bare src/missing_bare.py in prose and `weird/file.zzz`.
Windows: src\\alpha.py:60 end.
```
fenced src/hidden.py:1
two
```
"""
        rc, by, summ = self.vg(g)
        self.assertEqual(rc, 1)
        self.assertEqual(by["lib/nofile.py"]["status"], "STALE")
        self.assertEqual(by["src/alpha.py"]["status"], "ok")
        self.assertNotIn("https://example.com/x/y.py", by)
        self.assertEqual(by["src/alpha.py#L3"]["status"], "ok")
        self.assertEqual(by["src/alpha.py#L3-L9"]["status"], "ok")
        self.assertEqual(by["src/alpha.py#L60"]["status"], "STALE")
        self.assertEqual(by["src/missing_bare.py"]["status"], "STALE")
        self.assertEqual(by["src/alpha.py:60"]["status"], "STALE")
        self.assertEqual(summ["skipped_fenced_lines"], 2)
        self.assertEqual(summ["unparsed_candidates"], 1)  # `weird/file.zzz` looks like a path but has an unknown extension
        self.assertIn("checked ", summ["footer"])
        text = self.rm("--verify-guide", self.guide(g)).out
        self.assertIn("skipped 2 fenced-code lines; 1 unparsed candidates", text)

    def test_verify_guide_relative_link_from_a_guide_inside_the_repo(self):
        guide = self.repo / "docs" / "g.md"
        write(self.repo, "docs/g.md", "[up](../src/alpha.py) and [bad](../src/nope.py)\n")
        try:
            r = self.rm("--verify-guide", str(guide), "--json")
        finally:
            shutil.rmtree(self.repo / "docs", True) if not (self.repo / "docs" / "guide.md").exists() else guide.unlink()
        by = {x["ref"]: x for x in json.loads(r.out)["references"]}
        self.assertEqual(by["../src/alpha.py"]["status"], "ok")
        self.assertEqual(by["../src/nope.py"]["status"], "STALE")

    def test_guide_status_missing_current_stale(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "r"
            shutil.copytree(self.repo, repo)
            status = lambda: json.loads(cli(repo, "review-map", "--json").out)
            self.assertEqual(status()["guide_status"], "missing")
            head = git(repo, "rev-parse", "HEAD").out.strip()
            base = git(repo, "rev-parse", "main").out.strip()
            write(repo, "docs/review-guide.md", "<!-- review-guide: base=<sha> head=<sha> -->\n# guide\n")
            self.assertEqual(status()["guide_status"], "stale")  # placeholder marker
            write(repo, "docs/review-guide.md", f"<!-- review-guide: base={base} head={head} -->\n# guide\n")
            d = status()
            self.assertEqual(d["guide_status"], "current")
            self.assertIn("written for this head", d["guide_status_reason"])
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "guide")
            self.assertEqual(status()["guide_status"], "current", "only the guide (docs) changed since")
            write(repo, "README.md", "more docs\n")
            git(repo, "commit", "-q", "-am", "docs only")
            self.assertEqual(status()["guide_status"], "current")
            write(repo, "src/new_code.py", "x = 1\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "code")
            d = status()
            self.assertEqual(d["guide_status"], "stale")
            self.assertIn("code, tests or config changed", d["guide_status_reason"])
            text = cli(repo, "review-map").out
            self.assertIn("guide file docs/review-guide.md: stale", text)
            write(repo, "docs/other.md", f"<!-- review-guide: base={base} head={git(repo, 'rev-parse', 'HEAD').out.strip()} -->\n")
            write(repo, ".autocraft/config.yml", "review_guide_path: docs/other.md\n")
            self.assertEqual(status()["guide_status"], "current")  # configurable path
            self.assertEqual(status()["guide_path"], "docs/other.md")


class BlueprintTests(TempCase):
    """The opt-in workflow blueprint: a stdlib mini-YAML parser, `blueprint init/check` and the doctor rules."""
    BP = ".autocraft/blueprint.yaml"

    def project(self, team="starter"):
        proj = new_repo(self.tmp)
        cli(proj, "init", ".", "--tool", "claude-code", "--team", team, check=True)
        return proj

    def opted_in(self, team="starter"):
        proj = self.project(team)
        cli(proj, "blueprint", "init", ".", check=True)
        return proj

    def edit(self, proj, old, new):
        p = proj / self.BP
        t = p.read_text()
        self.assertIn(old, t)
        p.write_text(t.replace(old, new, 1))

    def problems(self, proj):
        d = cli(proj, "doctor", ".")
        return d, [l for l in d.out.splitlines() if l.startswith("PROBLEM")]

    def test_not_opted_in_means_no_change(self):
        proj = self.project()
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 0)
        self.assertNotIn("blueprint", d.out)
        c = cli(proj, "blueprint", "check", ".")
        self.assertEqual(c.returncode, 1)
        self.assertIn("blueprint init", c.out + c.err)

    def test_init_is_opt_in_and_never_overwrites(self):
        proj = self.opted_in()
        self.assertTrue((proj / self.BP).exists())
        (proj / self.BP).write_text((proj / self.BP).read_text() + "# mine\n")
        again = cli(proj, "blueprint", "init", ".")
        self.assertEqual(again.returncode, 0)
        self.assertIn("already exists", again.out)
        self.assertIn("# mine", (proj / self.BP).read_text())

    def test_blueprint_is_user_owned_not_generated(self):
        proj = self.opted_in()
        git(proj, "add", "-A")
        before = (proj / self.BP).read_text()
        for _ in range(2):  # sync twice: idempotent, and it never touches the file
            cli(proj, "sync", ".", check=True)
        self.assertEqual((proj / self.BP).read_text(), before)
        self.assertNotIn("blueprint.yaml", json.loads((proj / ".autocraft" / "manifest.json").read_text()))
        ga = (proj / ".gitattributes").read_text() if (proj / ".gitattributes").exists() else ""
        self.assertNotIn("blueprint.yaml", ga)

    def test_default_blueprint_passes_for_lean_and_full_teams(self):
        for team in ("starter", "web-product"):
            with self.subTest(team=team):
                shutil.rmtree(self.tmp, ignore_errors=True)
                self.tmp.mkdir(parents=True)
                proj = self.opted_in(team)
                d, probs = self.problems(proj)
                self.assertEqual(d.returncode, 0, d.out)
                self.assertEqual(probs, [])
                self.assertNotIn("nobody owns it", d.out)  # optional stages are skipped, not flagged
                self.assertIn("blueprint: OK", cli(proj, "blueprint", "check", ".").out)

    def test_release_must_be_human_only(self):
        proj = self.opted_in()
        self.edit(proj, "  release:\n    actor: human", "  release:\n    role: release-gatekeeper")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1)
        self.assertTrue(any("release" in x and "actor: human" in x for x in probs), d.out)

    def test_nothing_may_reach_the_end_without_the_human_release(self):
        proj = self.opted_in()
        self.edit(proj, "    next:\n      - { to: release }", "    next:\n      - { to: operate }")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1)
        self.assertTrue(any("without passing the human release" in x for x in probs), d.out)

    def test_review_rounds_can_tighten_but_not_loosen(self):
        proj = self.opted_in()
        self.edit(proj, "    review: { by: reviewer, max_rounds: config, on_exceed: needs-human }",
                  "    review: { by: reviewer, max_rounds: 2, on_exceed: needs-human }")
        self.assertEqual(self.problems(proj)[0].returncode, 0)  # config default is 3
        self.edit(proj, "max_rounds: 2", "max_rounds: 9")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1)
        self.assertTrue(any("more than max_review_rounds (3)" in x for x in probs), d.out)

    def test_review_loops_must_escalate_to_a_human(self):
        proj = self.opted_in()
        self.edit(proj, "on_exceed: needs-human }\n    writes: [\".autocraft", "on_exceed: keep-going }\n    writes: [\".autocraft")
        d, probs = self.problems(proj)
        self.assertTrue(any("on_exceed must be 'needs-human'" in x for x in probs), d.out)

    def test_required_gates_cannot_be_dropped(self):
        proj = self.opted_in()
        self.edit(proj, "    gate: { human: { when: { autonomy_level: [1, 2] } } }\n", "")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1)
        self.assertTrue(any("weakens it" in x and "architecture" in x for x in probs), d.out)

    def test_extra_gates_are_allowed(self):
        proj = self.opted_in()
        self.edit(proj, "    exit: \"reviewer VERDICT", "    gate: { human: true }\n    exit: \"reviewer VERDICT")
        self.assertEqual(self.problems(proj)[0].returncode, 0)

    def test_structure_errors_are_reported(self):
        proj = self.opted_in()
        self.edit(proj, "      - { to: ux-design }", "      - { to: nowhere }")
        self.edit(proj, "    role: ux-designer", "    role: wizard")
        self.edit(proj, "    exit: \"every story maps to screens and states\"", "    colour: red\n    exit: \"every story maps to screens and states\"")
        d, probs = self.problems(proj)
        text = "\n".join(probs)
        self.assertEqual(d.returncode, 1)
        for want in ("unknown stage 'nowhere'", "unknown role 'wizard'", "unknown key 'colour'", "'ux-design': not reachable"):
            self.assertIn(want, text)

    def test_a_dead_end_stage_is_reported(self):
        proj = self.opted_in()
        self.edit(proj, "    next:\n      - { to: onboarding }\n", "")
        d, probs = self.problems(proj)
        self.assertTrue(any("dead end" in x and "architecture" in x for x in probs), d.out)

    def test_labels_are_cross_checked_against_the_hand_written_protocol(self):
        proj = self.opted_in()
        self.edit(proj, "agent:release-ready]", "agent:shipped]")
        d, probs = self.problems(proj)
        self.assertTrue(any("'agent:shipped' is not in the protocol" in x for x in probs), d.out)
        self.assertIn("agent:release-ready belong to no stage", d.out)  # drift the other way is a warning

    def test_a_stage_nobody_owns_is_a_warning_not_a_failure(self):
        proj = self.opted_in()
        self.edit(proj, "    role: builder", "    role: release-gatekeeper")  # not in the lean team, and build is not optional
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 0, d.out)
        self.assertIn("'release-gatekeeper' is not in your team", d.out)

    def test_yaml_subset_parser_errors_name_the_line(self):
        ns = runpy.run_path(CLI, run_name="autocraft_blueprint_test")
        parse, err = ns["parse_mini_yaml"], ns["BlueprintError"]
        ok = parse("a: 1\nb:\n  - { x: [1, 2], y: 'q: r' }  # c\n  - z\nc: true\n")
        self.assertEqual(ok, {"a": 1, "b": [{"x": [1, 2], "y": "q: r"}, "z"], "c": True})
        for bad, frag in (("a: 1\na: 2\n", "duplicate key"), ("a:\n\tb: 1\n", "tabs"), ("a: { x: 1\n", "missing '}'"),
                          ("a: 'open\n", "unterminated"), ("just text\n", "line 1")):
            with self.assertRaises(err) as cm:
                parse(bad)
            self.assertIn(frag, str(cm.exception))

    def test_a_broken_file_is_a_problem_not_a_crash(self):
        proj = self.opted_in()
        (proj / self.BP).write_text("schema: autocraft-blueprint/v0\nstages: [oops\n")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1)
        self.assertTrue(any("blueprint.yaml" in x and "line 2" in x for x in probs), d.out)


    # --- found in review: rules that could be sidestepped, and malformed files that crashed doctor ---
    def test_a_required_gated_stage_cannot_be_deleted(self):
        proj = self.opted_in()
        t = (proj / self.BP).read_text()
        i, j = t.index("  spec:\n"), t.index("  ux-design:\n")
        (proj / self.BP).write_text(t[:i] + t[j:])
        self.edit(proj, "start: spec", "start: ux-design")
        self.edit(proj, "then: spec", "then: ux-design")
        d, probs = self.problems(proj)
        self.assertTrue(any("stage 'spec' is required" in x for x in probs), d.out)

    def test_a_required_gated_stage_cannot_dodge_its_gate_by_renaming(self):
        proj = self.opted_in()
        self.edit(proj, "  architecture:\n    role: architect", "  design-review:\n    role: architect")
        self.edit(proj, "to: architecture", "to: design-review")
        self.edit(proj, "    gate: { human: { when: { autonomy_level: [1, 2] } } }\n", "")
        d, probs = self.problems(proj)
        self.assertTrue(any("design-review" in x and "weakens it" in x for x in probs), d.out)

    def test_the_release_stage_cannot_be_optional_reviewed_or_the_start(self):
        proj = self.opted_in()
        self.edit(proj, "  release:\n    actor: human", "  release:\n    actor: human\n    optional: true")
        d, probs = self.problems(proj)
        self.assertTrue(any("release" in x and "optional" in x and "not allowed" in x for x in probs), d.out)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir(parents=True)
        proj = self.opted_in()
        self.edit(proj, "start: spec", "start: release")
        d, probs = self.problems(proj)
        self.assertTrue(any("start cannot be 'release'" in x for x in probs), d.out)

    def test_malformed_shapes_are_findings_not_tracebacks(self):
        for bad, frag in (("start: spec", "start: [a]"), ("labels: [agent:ready,", "labels: [{a: 1}, "),):
            with self.subTest(bad=bad):
                shutil.rmtree(self.tmp, ignore_errors=True)
                self.tmp.mkdir(parents=True)
                proj = self.opted_in()
                self.edit(proj, bad, frag)
                d = cli(proj, "doctor", ".")
                self.assertNotIn("Traceback", d.out + d.err)
                self.assertEqual(d.returncode, 1, d.out)
        proj = self.opted_in()
        (proj / self.BP).write_text("a: " + "[" * 3000 + "\n")
        d = cli(proj, "doctor", ".")
        self.assertNotIn("Traceback", d.out + d.err)
        self.assertIn("deep", d.out)
        (proj / self.BP).unlink()
        (proj / self.BP).mkdir()
        d = cli(proj, "doctor", ".")
        self.assertNotIn("Traceback", d.out + d.err)

    def test_boolean_gate_levels_are_rejected(self):
        proj = self.opted_in()
        self.edit(proj, "    gate: { human: { when: { autonomy_level: [1] } } }\n    next:\n      - { to: ux-design }", "    gate: { human: { when: { autonomy_level: [true] } } }\n    next:\n      - { to: ux-design }")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1, d.out)

    def test_a_loop_with_no_way_to_release_is_reported(self):
        proj = self.opted_in()
        self.edit(proj, "    next:\n      - { to: pre-release }", "    next:\n      - { to: build }")
        d, probs = self.problems(proj)
        self.assertTrue(any("'build'" in x and "cannot lead to the release stage" in x for x in probs), d.out)

    def test_a_builder_stage_must_have_a_review(self):
        proj = self.opted_in()
        self.edit(proj, "    review: { by: reviewer, max_rounds: config, on_exceed: needs-human }\n    writes: [\".autocraft", "    writes: [\".autocraft")
        d, probs = self.problems(proj)
        self.assertTrue(any("done by a builder needs a review" in x for x in probs), d.out)

    def test_parser_hints_and_byte_order_marks(self):
        ns = runpy.run_path(CLI, run_name="autocraft_blueprint_test2")
        parse, err = ns["parse_mini_yaml"], ns["BlueprintError"]
        self.assertEqual(parse("\ufeffa: 1\n"), {"a": 1})
        with self.assertRaises(err) as cm:
            parse("a:\n  - to: x\n")
        self.assertIn("write it inline", str(cm.exception))


    # --- found in review of #32: every hard rule must have a test that fails when the rule is deleted ---
    def lint(self, proj):
        """in-process (problems, warnings) for the project's blueprint; faster than a subprocess per case"""
        ns = runpy.run_path(CLI, run_name="autocraft_blueprint_lint")
        return ns["blueprint_findings"](proj)

    def assert_one_problem(self, proj, frag):
        problems, _, found = self.lint(proj)
        self.assertTrue(found)
        self.assertTrue(any(frag in x for x in problems), f"expected a problem containing {frag!r}, got {problems}")
        return problems

    def test_every_hard_rule_is_enforced(self):
        proj = self.opted_in()
        pristine = (proj / self.BP).read_text()
        self.assertEqual(self.lint(proj)[0], [])
        cases = [  # (what the rule is, text to find, replacement, problem fragment)
            ("schema", "schema: autocraft-blueprint/v0", "schema: autocraft-blueprint/v1", "schema must be"),
            ("unknown top-level key", "name: default\n", "name: default\ncolour: red\n", "unknown top-level key 'colour'"),
            ("role and actor are exclusive", "    role: ux-designer\n", "    role: ux-designer\n    actor: human\n", "set exactly one of role or actor"),
            ("a stage needs a role or an actor", "    role: ux-designer\n", "", "set exactly one of role or actor"),
            ("actor can only be human", "    role: ux-designer\n", "    actor: robot\n", "actor can only be 'human'"),
            ("gate holds only human", "gate: { human: { when: { autonomy_level: [1] } } }\n    next:\n      - { to: ux-design }", "gate: { bot: true }\n    next:\n      - { to: ux-design }", "gate can only hold 'human'"),
            ("gate.human is true or a mapping", "gate: { human: { when: { autonomy_level: [1] } } }\n    next:\n      - { to: ux-design }", "gate: { human: false }\n    next:\n      - { to: ux-design }", "gate.human must be true or a 'when' mapping"),
            ("gate.human.when holds only autonomy_level", "when: { autonomy_level: [1] } } }\n    next:\n      - { to: ux-design }", "when: { autonomy_level: [1], other: 2 } } }\n    next:\n      - { to: ux-design }", "gate.human.when must be"),
            ("gate levels are 1, 2 or 3", "when: { autonomy_level: [1] } } }\n    next:\n      - { to: ux-design }", "when: { autonomy_level: [4] } } }\n    next:\n      - { to: ux-design }", "gate.human.when must be"),
            ("on_anomaly.then must be a stage", "then: spec", "then: nowhere", "on_anomaly must be"),
            ("on_anomaly.then must be text, not a list", "then: spec", "then: [spec]", "on_anomaly must be"),
            ("on_anomaly takes only write and then", "then: spec }", "then: spec, extra: 1 }", "on_anomaly must be"),
            ("end is a boolean", "    end: true", "    end: \"yes\"", "end must be true or false"),
            ("some stage must be the end", "    end: true", "    next:\n      - { to: spec }", "no stage is marked end: true"),
            ("unknown review key", "review: { by: reviewer, max_rounds: config,", "review: { by: reviewer, speed: fast, max_rounds: config,", "unknown review key 'speed'"),
            ("review.by must be a known role", "review: { by: reviewer, max_rounds: config,", "review: { by: wizard, max_rounds: config,", "review.by 'wizard' is not a known role"),
            ("max_rounds is not a boolean", "review: { by: reviewer, max_rounds: config,", "review: { by: reviewer, max_rounds: true,", "max_rounds must be a number"),
            ("max_rounds is at least 1", "review: { by: reviewer, max_rounds: config,", "review: { by: reviewer, max_rounds: 0,", "max_rounds must be a number"),
            ("optional is a real boolean (no)", "    role: ux-designer\n    optional: true", "    role: ux-designer\n    optional: no", "optional must be true or false"),
            ("optional is a real boolean (quoted)", "    role: ux-designer\n    optional: true", "    role: ux-designer\n    optional: \"false\"", "optional must be true or false"),
            ("next must be a list", "    next:\n      - { to: ux-design }", "    next: ux-design", "next must be a list"),
            ("next.when is text", "      - { to: ux-design }", "      - { to: ux-design, when: [a] }", "each next entry"),
            ("labels is a list", "labels: [agent:release-ready]", "labels: agent:release-ready", "labels must be a list"),
        ]
        for what, old, new_, frag in cases:
            with self.subTest(rule=what):
                (proj / self.BP).write_text(pristine)
                self.edit(proj, old, new_)
                self.assert_one_problem(proj, frag)

    def test_independent_review_is_enforced_for_builder_stages(self):
        proj = self.opted_in()
        review = "review: { by: reviewer, max_rounds: config, on_exceed: needs-human }"
        pristine = (proj / self.BP).read_text()
        bad = {"by: developer": "review: { by: developer, max_rounds: config, on_exceed: needs-human }",
               "by: builder (the alias for the builders)": "review: { by: builder, max_rounds: config, on_exceed: needs-human }",
               "another builder": "review: { by: backend-developer, max_rounds: config, on_exceed: needs-human }",
               "no by": "review: { max_rounds: config, on_exceed: needs-human }",
               "a non-reviewer role": "review: { by: ux-designer, max_rounds: config, on_exceed: needs-human }"}
        for what, text in bad.items():
            with self.subTest(what=what):
                (proj / self.BP).write_text(pristine)
                self.edit(proj, review, text)
                self.assert_one_problem(proj, "needs review.by set to a reviewer role")
        for by in ("reviewer", "pr-reviewer", "qa-engineer"):
            with self.subTest(by=by):
                (proj / self.BP).write_text(pristine)
                self.edit(proj, review, review.replace("by: reviewer", f"by: {by}"))
                self.assertEqual(self.lint(proj)[0], [])
        (proj / self.BP).write_text(pristine)  # a concrete builder role is held to the same rule
        self.edit(proj, "    role: builder", "    role: developer")
        self.assertEqual(self.lint(proj)[0], [])
        self.edit(proj, review, review.replace("by: reviewer", "by: developer"))
        self.assert_one_problem(proj, "needs review.by set to a reviewer role")
        d = cli(proj, "doctor", ".")  # and through the CLI, as a user would meet it
        self.assertEqual(d.returncode, 1, d.out)
        self.assertIn("independent review is not optional", d.out)

    def test_a_malformed_on_anomaly_list_does_not_hide_other_findings(self):
        proj = self.opted_in()
        self.edit(proj, "then: spec", "then: [a]")
        self.edit(proj, "    role: ux-designer", "    role: wizard")
        problems = self.assert_one_problem(proj, "on_anomaly must be")
        self.assertTrue(any("unknown role 'wizard'" in x for x in problems), problems)
        self.assertFalse(any("TypeError" in x for x in problems), problems)

    def test_custom_roles_count_as_known_roles(self):
        proj = self.opted_in()
        self.edit(proj, "    role: ux-designer", "    role: house-designer")
        self.assert_one_problem(proj, "unknown role 'house-designer'")
        roles = proj / ".autocraft" / "custom" / "roles"
        roles.mkdir(parents=True, exist_ok=True)
        (roles / "house-designer.md").write_text("---\nid: house-designer\ntitle: House designer\ncategory: design\nabilities: [read]\ndescription: x\n---\nDo it.\n")
        problems, _, _ = self.lint(proj)
        self.assertEqual([x for x in problems if "house-designer" in x], [])
        d = cli(proj, "doctor", ".")
        self.assertNotIn("Traceback", d.out + d.err)
        self.assertNotIn("unknown role 'house-designer'", d.out)

    def test_the_meta_only_setup_team_does_not_crash_the_blueprint_check(self):
        proj = new_repo(self.tmp)
        cli(proj, "init", ".", "--tool", "claude-code", "--team", "setup", check=True)
        cli(proj, "blueprint", "init", ".", check=True)
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 0, d.out + d.err)
        self.assertNotIn("Traceback", d.out + d.err)
        self.assertIn("'build': role 'builder' is not in your team", d.out)  # nobody owns the build stage: a warning, not a failure
        self.assertIn("blueprint: OK", cli(proj, "blueprint", "check", ".").out)
        # a roster that cannot be resolved (here a bogus roles_add) falls back to an empty team instead of exiting
        cfg = proj / ".autocraft" / "config.yml"
        cfg.write_text(cfg.read_text().replace("roles_add: []", "roles_add: [no-such-role]"))
        problems, warnings, found = self.lint(proj)
        self.assertTrue(found)
        self.assertEqual(problems, [])
        self.assertTrue(any("nobody owns it" in w for w in warnings), warnings)

    def test_an_unreadable_deeply_nested_file_says_so(self):
        proj = self.opted_in()
        ns = runpy.run_path(CLI, run_name="autocraft_blueprint_deep")
        deep = "".join(" " * i + "k:\n" for i in range(40)) + " " * 40 + "v: 1\n"
        with self.assertRaises(ns["BlueprintError"]) as cm:
            ns["parse_mini_yaml"](deep)
        self.assertIn("nested more than 20 levels", str(cm.exception))
        (proj / self.BP).write_text(deep)
        d = cli(proj, "doctor", ".")
        self.assertEqual(d.returncode, 1)
        self.assertIn("nested more than 20 levels", d.out)
        # and if Python's own recursion limit is hit first, it is reported as nesting, not as an unreadable file
        def boom(text):
            raise RecursionError()
        with unittest.mock.patch.dict(ns["blueprint_findings"].__globals__, {"parse_mini_yaml": boom}):
            problems, _, found = ns["blueprint_findings"](proj)
        self.assertTrue(found)
        self.assertEqual(len(problems), 1)
        self.assertIn("nested too deeply", problems[0])
        self.assertNotIn("could not read", problems[0])

    def test_parser_rejects_what_it_would_otherwise_guess(self):
        ns = runpy.run_path(CLI, run_name="autocraft_blueprint_strict")
        parse, err = ns["parse_mini_yaml"], ns["BlueprintError"]
        cases = [
            ("a: { x: 1 y: 2 }\n", "contains a colon"),
            ("a: [a,,b]\n", "empty item"),
            ("a: [,]\n", "empty item"),
            ("a: { x: 1, , y: 2 }\n", "empty item"),
            ("a: &x 1\n", "anchors"),
            ("a: *x\n", "anchors"),
            ("a: !tag x\n", "tags"),
            ("a: [&x 1]\n", "anchors"),
            ("a: |\n  text\n", "block text"),
            ("a: >\n  text\n", "block text"),
            ("a: - x\n", "same line as its key"),
            ("a: b: c\n", "contains a colon"),
            ("a:\n- x\n", "indent list items under their key"),
            ("a:\n  next:\n  - { to: x }\n", "indent list items under their key"),
            ("---\na: 1\n", "document markers"),
            ("a: 1\n...\n", "document markers"),
            ("a: { x: 1, x: 2 }\n", "duplicate key 'x'"),
        ]
        for text, frag in cases:
            with self.subTest(text=text):
                with self.assertRaises(err) as cm:
                    parse(text)
                self.assertIn(frag, str(cm.exception))
                self.assertRegex(str(cm.exception), r"^line \d+: ")
        # things that must keep working
        self.assertEqual(parse("a: [x, y,]\nb: { p: 1, }\nc: 'q: r'\nd: http://example.com/x\ne: 'a, b'\n"),
                         {"a": ["x", "y"], "b": {"p": 1}, "c": "q: r", "d": "http://example.com/x", "e": "a, b"})
        self.assertEqual(parse("a: '*.md'\nb: \"&x\"\nc: [docs/*.md]\n"), {"a": "*.md", "b": "&x", "c": ["docs/*.md"]})

    def test_next_when_is_a_note_and_is_not_evaluated(self):
        proj = self.opted_in()
        self.edit(proj, "      - { to: ux-design }", "      - { to: ux-design, when: \"spec approved\" }")
        self.assertEqual(self.lint(proj)[0], [])

    def test_optional_must_be_a_real_boolean_through_doctor(self):
        proj = self.opted_in()
        self.edit(proj, "    role: ux-designer\n    optional: true", "    role: ux-designer\n    optional: no")
        d, probs = self.problems(proj)
        self.assertEqual(d.returncode, 1, d.out)
        self.assertTrue(any("optional must be true or false" in x for x in probs), d.out)


class DocsCheckTests(TempCase):
    """scripts/check_docs.py: documentation is part of every change (CONTRIBUTING.md)."""
    CHECK = ROOT / "scripts" / "check_docs.py"

    def mod(self):
        return runpy.run_path(str(self.CHECK), run_name="check_docs_test")

    def tree(self):
        """a throw-away copy of the parts of the repo the consistency check reads"""
        def skip(d, names):
            out = {n for n in names if n in (".git", "node_modules", "__pycache__")}
            if Path(d) == ROOT:
                out |= {n for n in names if n in (".autocraft", ".claude", "work")}
            if Path(d) == ROOT / "docs":
                out |= {n for n in names if n in ("architecture", "adr", "specs")}  # installs generate these
            return out
        dst = self.tmp / "repo"
        shutil.copytree(ROOT, dst, ignore=skip)
        return dst

    def test_this_repository_passes(self):
        self.assertEqual(self.mod()["check_consistency"](ROOT), [])

    def test_a_command_missing_from_the_readme_is_reported(self):
        t = self.tree()
        r = (t / "README.md").read_text()
        (t / "README.md").write_text("\n".join(l for l in r.splitlines() if "blueprint" not in l))
        self.assertTrue(any("README.md" in p and "blueprint" in p for p in self.mod()["check_consistency"](t)))

    def test_a_command_missing_from_the_docstring_is_reported(self):
        t = self.tree()
        c = (t / "bin" / "autocraft").read_text().replace("    autocraft blueprint init|check [DIR] opt in to a checkable description of the workflow (.autocraft/blueprint.yaml)\n", "")
        (t / "bin" / "autocraft").write_text(c)
        self.assertTrue(any("docstring" in p and "blueprint" in p for p in self.mod()["check_consistency"](t)))

    def test_an_unlinked_doc_and_a_broken_link_are_reported(self):
        t = self.tree()
        (t / "docs" / "reference" / "orphan.md").write_text("# Orphan\n")
        (t / "docs" / "reference" / "lifecycle.md").write_text((t / "docs" / "reference" / "lifecycle.md").read_text() + "\n[gone](nope.md)\n")
        out = "\n".join(self.mod()["check_consistency"](t))
        self.assertIn("orphan.md: not linked from any other doc", out)
        self.assertIn("lifecycle.md: broken link (nope.md)", out)

    def test_links_inside_code_fences_are_ignored(self):
        t = self.tree()
        (t / "docs" / "reference" / "lifecycle.md").write_text((t / "docs" / "reference" / "lifecycle.md").read_text() + "\n```\n[example](not-a-file.md)\n```\n")
        self.assertEqual(self.mod()["check_consistency"](t), [])

    def test_stale_counts_in_the_readme_are_reported(self):
        t = self.tree()
        r = (t / "README.md").read_text()
        self.assertRegex(r, r"\d+ archetypes")
        (t / "README.md").write_text(re.sub(r"(\d+) archetypes", "99 archetypes", r, count=1))
        self.assertTrue(any("says 99 archetypes" in p for p in self.mod()["check_consistency"](t)))

    def change_repo(self, *files):
        repo = new_repo(self.tmp / "g")
        write(repo, "README.md", "# x\n")
        write(repo, "bin/tool", "v1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        git(repo, "switch", "-q", "-c", "work")
        for f in files:
            write(repo, f, "changed\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "change")
        return repo

    def test_a_framework_change_without_docs_fails(self):
        repo = self.change_repo("bin/tool")
        out = self.mod()["check_changed"](repo, "main")
        self.assertEqual(len(out), 1)
        self.assertIn("no documentation did", out[0])

    def test_a_framework_change_with_docs_passes(self):
        for docs in ("README.md", "docs/reference/x.md", "CONTRIBUTING.md"):
            with self.subTest(docs=docs):
                shutil.rmtree(self.tmp / "g", ignore_errors=True)
                repo = self.change_repo("bin/tool", docs)
                self.assertEqual(self.mod()["check_changed"](repo, "main"), [])

    def test_na_label_and_non_framework_changes_pass(self):
        repo = self.change_repo("bin/tool")
        self.assertEqual(self.mod()["check_changed"](repo, "main", na=True), [])
        shutil.rmtree(self.tmp / "g")
        repo = self.change_repo("examples/app/code.py")  # examples are not framework files
        self.assertEqual(self.mod()["check_changed"](repo, "main"), [])

    def test_the_pr_description_needs_a_docs_impact_section(self):
        repo = self.change_repo("bin/tool", "README.md")
        chk = self.mod()["check_changed"]
        self.assertTrue(any("Docs impact" in p for p in chk(repo, "main", body="## Summary\nstuff\n")))
        self.assertEqual(chk(repo, "main", body="## Summary\nx\n\n## Docs impact\n- README: updated\n"), [])

    def test_tests_and_ci_scripts_are_not_gated(self):
        repo = self.change_repo("scripts/test_cli.py")
        self.assertEqual(self.mod()["check_changed"](repo, "main"), [])

    def test_an_empty_docs_impact_section_fails(self):
        chk = self.mod()["check_docs_impact"]
        template = "## Docs impact\n<!-- say what changed -->\n- User docs:\n- Product docs (README):\n- Tech docs:\n\n## Risk\nlow\n"
        self.assertEqual(len(chk(template)), 1)
        one = chk(template.replace("- User docs:\n", "- User docs: none: no user-facing change\n"))
        self.assertTrue(any("'- Product docs (README):' is empty" in p for p in one), one)  # one answered line is not enough
        self.assertEqual(chk("## Docs impact\nnone: typo in a script comment\n"), [])
        self.assertEqual(len(chk("```\n## Docs impact\n- README: x\n```\n")), 1)  # a heading inside a code fence is not a section

    def test_link_parsing_handles_parentheses_encoding_and_angle_brackets(self):
        t = self.tree()
        (t / "docs" / "reference" / "my file (1).md").write_text("# x\n")
        lc = t / "docs" / "reference" / "lifecycle.md"
        lc.write_text(lc.read_text() + "\n[a](my%20file%20(1).md) [b](<my file (1).md>) [c](lifecycle.md?plain=1)\n")
        self.assertEqual(self.mod()["check_consistency"](t), [])

    def test_a_missing_readme_count_phrase_fails_instead_of_skipping(self):
        t = self.tree()
        r = (t / "README.md").read_text()
        (t / "README.md").write_text(re.sub(r"\d+ archetypes", "many archetypes", r))
        self.assertTrue(any("could not find the count" in p for p in self.mod()["check_consistency"](t)))

    def test_the_readme_check_needs_a_table_row(self):
        t = self.tree()
        r = (t / "README.md").read_text()
        (t / "README.md").write_text("\n".join(l if "blueprint" not in l else "Some prose about autocraft and the blueprint command." for l in r.splitlines()))
        self.assertTrue(any("README.md" in p and "blueprint" in p for p in self.mod()["check_consistency"](t)))

    # --- found in review of #33 ---
    def lc(self, t):
        return t / "docs" / "reference" / "lifecycle.md"

    def test_links_inside_inline_code_are_ignored(self):
        t = self.tree()
        self.lc(t).write_text(self.lc(t).read_text() + "\nWrite `[x](nope.md)` or ``[y](also-nope.md)`` to link.\n\n~~~\n[z](nope3.md)\n~~~\n")
        self.assertEqual(self.mod()["check_consistency"](t), [])
        self.lc(t).write_text(self.lc(t).read_text() + "\nbut [real](nope4.md) is still checked\n")
        self.assertTrue(any("nope4.md" in p for p in self.mod()["check_consistency"](t)))

    def test_reference_style_links_count_and_are_checked(self):
        t = self.tree()
        (t / "docs" / "reference" / "refonly.md").write_text("# Linked by reference only\n")
        self.lc(t).write_text(self.lc(t).read_text() + "\nSee [the page][r] and [gone][g].\n\n[r]: refonly.md\n[g]: <missing page.md> \"title\"\n[web]: https://example.com/x\n")
        out = self.mod()["check_consistency"](t)
        self.assertFalse(any("refonly.md" in p for p in out), out)  # linked, so not an orphan
        self.assertTrue(any("missing page.md" in p and "broken link" in p for p in out), out)
        self.assertFalse(any("example.com" in p for p in out), out)

    def test_two_orphan_docs_that_only_link_to_each_other_are_reported(self):
        t = self.tree()
        d = t / "docs" / "reference"
        (d / "orphan-a.md").write_text("# A\n[b](orphan-b.md)\n")
        (d / "orphan-b.md").write_text("# B\n[a](orphan-a.md) and [itself](orphan-b.md)\n")
        out = self.mod()["check_consistency"](t)
        self.assertTrue(any("orphan-a.md" in p and "not reachable" in p for p in out), out)
        self.assertTrue(any("orphan-b.md" in p and "not reachable" in p for p in out), out)
        self.lc(t).write_text(self.lc(t).read_text() + "\n[a](orphan-a.md)\n")  # one real link from the tree makes both reachable
        self.assertEqual(self.mod()["check_consistency"](t), [])

    def test_a_doc_linked_only_from_an_unreachable_doc_is_reported_with_a_precise_message(self):
        t = self.tree()
        d = t / "docs" / "reference"
        (d / "lonely.md").write_text("# Lonely\n")
        (d / "island.md").write_text("# Island\n[lonely](lonely.md)\n")
        out = "\n".join(self.mod()["check_consistency"](t))
        self.assertIn("island.md: not linked from any other doc", out)
        self.assertIn("lonely.md: not reachable", out)

    def test_docs_impact_ignores_a_heading_inside_an_html_comment(self):
        chk = self.mod()["check_docs_impact"]
        self.assertEqual(len(chk("<!--\n## Docs impact\n- README: updated\n-->\n## Risk\nlow\n")), 1)
        self.assertEqual(chk("<!-- note -->\n## Docs impact\n<!-- ## Docs impact -->\n- README: updated\n"), [])
        self.assertEqual(chk("## Docs impact\r\n- README: updated\r\n"), [])  # a body from the GitHub UI

    def test_docs_impact_needs_every_kind_answered_and_not_tbd(self):
        chk = self.mod()["check_docs_impact"]
        full = ("## Docs impact\n- User docs (docs/user): updated the guide\n- Product docs (README, docs/README): README row added\n"
                "- Tech docs (docs/reference, CLI docstring): none: no new option\n- Architecture docs (protocol, lifecycle, guardrails): protocol 17\n"
                "- Examples and README: none: no example shows it\n")
        self.assertEqual(chk(full), [])
        for placeholder in ("TBD", "tbd", "TODO", "?", "none", "N/A"):
            with self.subTest(placeholder=placeholder):
                out = chk(full.replace("none: no new option", placeholder))
                self.assertEqual(len(out), 1, out)
                self.assertIn("Tech docs", out[0])
        out = chk(full.replace("- Tech docs (docs/reference, CLI docstring): none: no new option\n", ""))
        self.assertTrue(any("no line for tech docs" in p for p in out), out)  # dropping a kind's line is not an answer
        self.assertEqual(len(chk(full.replace("updated the guide", ""))), 1)
        self.assertEqual(chk("## Docs impact\n- README: updated\n"), [])  # free-form answers stay allowed

    def test_the_kinds_the_check_knows_are_the_ones_the_template_lists(self):
        ns = self.mod()
        for tpl in (ROOT / ".github" / "pull_request_template.md",):
            section = tpl.read_text().split("## Docs impact", 1)[1].split("\n## ", 1)[0]
            kinds = [ns["kind_line"](ln)[0] for ln in section.splitlines() if ns["kind_line"](ln)]
            self.assertEqual(sorted(kinds), sorted(ns["DOC_KINDS"]))

    def test_the_readmes_of_archetypes_and_capabilities_are_not_framework_changes(self):
        chk = self.mod()["check_changed"]
        for f in ("archetypes/README.md", "capabilities/README.md"):
            with self.subTest(f=f):
                shutil.rmtree(self.tmp / "g", ignore_errors=True)
                self.assertEqual(chk(self.change_repo(f), "main"), [])
        shutil.rmtree(self.tmp / "g")
        out = chk(self.change_repo("capabilities/payments.md"), "main")  # a real capability file is still framework
        self.assertEqual(len(out), 1)

    def test_examples_satisfy_the_docs_gate(self):
        shutil.rmtree(self.tmp / "g", ignore_errors=True)
        self.assertEqual(self.mod()["check_changed"](self.change_repo("bin/tool", "examples/app/README.md"), "main"), [])

    def test_docs_path_prefix_is_not_confused_with_a_similar_name(self):
        shutil.rmtree(self.tmp / "g", ignore_errors=True)
        out = self.mod()["check_changed"](self.change_repo("bin/tool", "docs-old/x.md", "examples-old/y.py"), "main")
        self.assertEqual(len(out), 1)

    def test_the_workflow_cancels_superseded_runs(self):
        wf = (ROOT / ".github" / "workflows" / "docs-check.yml").read_text()
        self.assertRegex(wf, r"(?m)^concurrency:")
        self.assertIn("cancel-in-progress: true", wf)
        self.assertIn("github.event.pull_request.number", wf)

    def test_the_rule_is_in_the_protocol_the_roles_and_the_templates(self):
        read = lambda *p: (ROOT.joinpath(*p)).read_text()
        self.assertIn("docs updated by default", read("docs", "protocol.md"))
        self.assertIn("Docs are part of the change", read("roles", "developer.md"))
        self.assertIn("missing or stale doc is `[MAJOR]`", read("roles", "pr-reviewer.md"))
        self.assertIn("user, product, tech and architecture docs", read("roles", "technical-writer.md"))
        self.assertIn("## Docs impact", read("templates", "github", "pull_request_template.md"))
        self.assertIn("## Docs impact", read(".github", "pull_request_template.md"))
        self.assertIn("documentation is part of every change", read("CONTRIBUTING.md").lower())


if __name__ == "__main__":
    unittest.main(verbosity=1)
