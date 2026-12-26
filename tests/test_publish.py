import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class PublishTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "site"
        self.repo.mkdir()
        skill = Path(".claude/skills/html-report")
        shutil.copytree(Path(__file__).resolve().parents[1] / skill, self.repo / skill)
        self.script = self.repo / skill / "scripts/publish.py"
        (self.repo / skill / "config.json").write_text(json.dumps({"base_url": "https://reports.invalid"}))
        self.manifest = self.repo / "reports/manifest.json"
        self.manifest.parent.mkdir()
        self.manifest.write_text("[]\n")
        self.file = self.repo / "reports/review #1.html"
        self.file.write_text("<title>Test</title>")
        self.env = dict(os.environ, GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True,
                                       stderr=subprocess.PIPE, env=self.env).strip()

    def init(self):
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Report test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("add", "reports/manifest.json")
        self.git("commit", "-m", "Initial index")

    def publish(self, *args):
        return subprocess.run([sys.executable, str(self.script), str(self.file), "Report", *args],
                              capture_output=True, text=True, cwd=self.repo, env=self.env)

    def test_only_draft_can_omit_index_title(self):
        before = self.file.read_bytes()
        for mode in (["--draft"], [], ["--manifest-only"], ["--no-push"]):
            result = subprocess.run([sys.executable, str(self.script), str(self.file), *mode],
                                    capture_output=True, text=True, cwd=self.repo, env=self.env)
            if mode == ["--draft"]:
                self.assertEqual(result.returncode, 0)
                self.assertIn(str(self.file.resolve()), result.stdout)
            else:
                self.assertEqual(result.returncode, 2)
                self.assertIn("index title is required", result.stderr)
            self.assertEqual(self.file.read_bytes(), before)
            self.assertEqual(self.manifest.read_bytes(), b"[]\n")

    def test_local_preview_in_unpacked_zip(self):
        result = self.publish("--draft")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.manifest.read_bytes(), b"[]\n")
        self.assertNotIn("https://", result.stdout)
        self.assertIn("HTML title is unchanged", result.stderr)
        self.assertFalse((self.repo / ".git").exists())

    def test_commit_is_scoped_and_no_push_is_local(self):
        self.init()
        (self.repo / "private").write_text("for later")
        self.git("add", "private")
        (self.repo / "unrelated").write_text("stay local")
        self.assertEqual(self.publish("--draft").returncode, 0)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "private")
        result = self.publish("--no-push")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("https://", result.stdout)
        self.assertEqual(set(self.git("show", "--format=", "--name-only").splitlines()),
                         {"reports/review #1.html", "reports/manifest.json"})
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "private")

    def test_index_only_is_explicit(self):
        self.init()
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.publish("--manifest-only").returncode, 0)
        self.assertEqual(json.loads(self.manifest.read_text())[0]["file"], self.file.name)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_invalid_index_remains_intact(self):
        self.init()
        for content in ("{", "{}", "[15]", "[{}]"):
            self.manifest.write_text(content)
            self.assertNotEqual(self.publish("--no-push").returncode, 0)
            self.assertEqual(self.manifest.read_text(), content)

    def test_reject_file_outside_reports_and_conflicting_modes(self):
        self.init()
        self.assertNotEqual(self.publish("--draft", "--no-push").returncode, 0)
        self.file = self.file.rename(self.repo / "other.html")
        self.assertNotEqual(self.publish("--no-push").returncode, 0)
        self.assertEqual(self.manifest.read_bytes(), b"[]\n")

    def test_failed_push_has_no_public_link(self):
        self.init()
        previous = self.git("rev-parse", "HEAD")
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Push failed", result.stderr)
        self.assertNotIn("https://", result.stdout)
        self.assertNotEqual(self.git("rev-parse", "HEAD"), previous)

    def test_local_bare_remote_and_encoded_url(self):
        self.init()
        remote = self.repo.parent / "local.git"
        self.git("init", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "--set-upstream", "origin", "main")
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://reports.invalid/reports/review%20%231.html", result.stdout)
        self.assertEqual(self.git("--git-dir", str(remote), "rev-parse", "main"), self.git("rev-parse", "HEAD"))
