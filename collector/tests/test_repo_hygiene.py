"""Repository hygiene test ensuring no secrets, tokens, or personal identifiers are committed."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

FORBIDDEN_EXTENSIONS = (
    ".har",
    ".token",
    ".jks",
    ".keystore",
    ".KeyStore",
    ".p12",
    ".pfx",
    ".pem",
    ".key",
    ".crt",
    ".cer",
    ".der",
    ".ovpn",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".apk",
    ".aab",
    ".ap_",
    ".dex",
    ".hprof",
    ".log",
)

FORBIDDEN_FILENAMES = (
    "auth.json",
    "google-services.json",
    "local.properties",
    "keystore.properties",
    "signing.properties",
    "config.yaml",
    "config.yml",
    "config.json",
    "id_rsa",
    "id_ed25519",
    ".DS_Store",
    "Thumbs.db",
    ".env",
)

FORBIDDEN_FILENAMES_LOWER = frozenset(n.lower() for n in FORBIDDEN_FILENAMES)

# Regex patterns matching potential leaked secrets, private keys, or personal home paths
PATTERN_PEM_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PATTERN_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
PATTERN_XAI_KEY = re.compile(r"xai-[A-Za-z0-9_-]{16,}")
PATTERN_GOOGLE_KEY = re.compile(r"AIza[0-9A-Za-z_-]{35}")
PATTERN_GOOGLE_OAUTH = re.compile(r"ya29\.[A-Za-z0-9_-]{20,}")
PATTERN_OPENAI_KEY = re.compile(r"sk-[A-Za-z0-9_-]{20,}")
PATTERN_ANTHROPIC_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")
PATTERN_GITHUB_TOKEN = re.compile(r"(?:gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{20,})")
PATTERN_GITLAB_TOKEN = re.compile(r"glpat-[A-Za-z0-9_-]{20,}")
PATTERN_SLACK_TOKEN = re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")
PATTERN_AWS_KEY = re.compile(r"AKIA[0-9A-Z]{16}")
# Personal home directory patterns (avoid literal / U s e r s or / h o m e in this test file)
PATTERN_MAC_USER_PATH = re.compile(r"/" + r"Users" + r"/[a-zA-Z0-9][a-zA-Z0-9._-]*")
PATTERN_LINUX_HOME_PATH = re.compile(r"/" + r"home" + r"/[a-zA-Z0-9][a-zA-Z0-9._-]*")
PATTERN_CONFLICT_MARKER = re.compile(r"^(?:<{7} |={7}$|>{7} )")
PATTERN_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z][A-Za-z0-9.-]*\.[A-Za-z]{2,}\b")
ALLOWED_EMAIL_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example.test",
    "example.invalid",
    "bots.invalid",
    "users.noreply.github.com",
)
# noreply@anthropic.com is the shared bot address in Claude Code's default
# Co-Authored-By trailer; agent-workflow-kit >= 1.12.3 allows exactly it (and
# its own test-workflow.sh fixtures embed it). Any other anthropic.com mailbox
# is still refused.
ALLOWED_EMAIL_EXACT = ("noreply@github.com", "noreply@anthropic.com")


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def kit_plan_headings():
    """Return the [PLAN] headings the installed kit requires.

    They are read from the kit-managed scripts/gh-issue-workflow.sh, so a kit
    upgrade that changes the list updates this fixture as well, and nobody has
    to maintain a second copy of it.
    """
    path = os.path.join(_REPO_ROOT, "scripts", "gh-issue-workflow.sh")
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    match = re.search(r"^required = \(([^)]*)\)", source, re.MULTILINE)
    if not match:
        raise AssertionError(
            "kit plan-heading tuple not found in scripts/gh-issue-workflow.sh; "
            "update kit_plan_headings() for the new kit"
        )
    names = re.findall(r"[\"']([a-z]+)[\"']", match.group(1))
    if not names:
        raise AssertionError("kit plan-heading tuple is empty")
    return [name.capitalize() for name in names]


def kit_plan_body(text):
    """Wrap text in a [PLAN] body that carries every kit-required heading."""
    sections = "\n\n".join(f"### {name}\n- Synthetic fixture." for name in kit_plan_headings())
    return f"{text}\n\n{sections}"


class TestRepoFreeOfSecretsAndPersonalIdentifiers(unittest.TestCase):
    """Verify repository is completely free of secrets, tokens, and personal identifiers."""

    def setUp(self):
        # Determine repository root
        cur_dir = os.path.dirname(os.path.abspath(__file__))
        self.repo_root = os.path.abspath(os.path.join(cur_dir, "..", ".."))

    def test_no_forbidden_files_exist(self):
        """Ensure no forbidden secret, keystore, binary, or database files are present in the repo."""
        forbidden_found = []
        for root, dirs, files in os.walk(self.repo_root):
            # Skip .git, local virtual environments, and build output directories
            for skip in (".git", ".venv", "__pycache__", "build", ".gradle", ".kotlin"):
                if skip in dirs:
                    dirs.remove(skip)

            for name in files:
                rel_path = os.path.relpath(os.path.join(root, name), self.repo_root)
                # Case-insensitive, like the pre-commit hooks: CONFIG.JSON is still config.json.
                f = name.lower()
                if f in FORBIDDEN_FILENAMES_LOWER and f != ".env.example":
                    forbidden_found.append(rel_path)
                elif f.startswith(".env.") and f != ".env.example":
                    forbidden_found.append(rel_path)
                elif f.endswith((".local.json", ".local.yaml", ".local.yml")):
                    forbidden_found.append(rel_path)
                elif any(f.endswith(ext) for ext in FORBIDDEN_EXTENSIONS):
                    forbidden_found.append(rel_path)

        self.assertEqual(
            forbidden_found,
            [],
            f"Found forbidden credential/binary/database files: {forbidden_found}",
        )

    def test_no_secrets_or_personal_identifiers_in_code_or_docs(self):
        """Scan all text files for leaked tokens, keys, conflict markers, and personal home paths."""
        violations = []
        skip_dirs = {".git", ".venv", "__pycache__", ".agents", "build", ".gradle", ".kotlin"}
        skip_files = {
            "test_repo_hygiene.py",  # Contains regex definitions
            "pre-commit",            # Contains pre-commit hook regex definitions
            "commit-msg",            # Contains commit-msg hook regex definitions
            "pre-push",              # Contains pre-push hook regex definitions
        }

        text_extensions = (
            ".py",
            ".md",
            ".txt",
            ".json",
            ".yaml",
            ".yml",
            ".toml",
            ".sh",
            ".kt",
            ".kts",
            ".xml",
            ".gradle",
        )

        for root, dirs, files in os.walk(self.repo_root):
            dirs[:] = [d for d in dirs if d not in skip_dirs]

            for f in files:
                if f in skip_files:
                    continue
                if not any(f.endswith(ext) for ext in text_extensions):
                    continue

                full_path = os.path.join(root, f)
                rel_path = os.path.relpath(full_path, self.repo_root)

                try:
                    with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                        lines = fh.readlines()
                except Exception:
                    continue

                for line_num, line in enumerate(lines, start=1):
                    # Check secrets & paths
                    for pat, name in [
                        (PATTERN_PEM_KEY, "PEM Private Key"),
                        (PATTERN_JWT, "JWT"),
                        (PATTERN_XAI_KEY, "xAI Key"),
                        (PATTERN_GOOGLE_KEY, "Google API Key"),
                        (PATTERN_GOOGLE_OAUTH, "Google OAuth Token"),
                        (PATTERN_OPENAI_KEY, "OpenAI Key"),
                        (PATTERN_ANTHROPIC_KEY, "Anthropic Key"),
                        (PATTERN_GITHUB_TOKEN, "GitHub Token"),
                        (PATTERN_GITLAB_TOKEN, "GitLab Token"),
                        (PATTERN_SLACK_TOKEN, "Slack Token"),
                        (PATTERN_AWS_KEY, "AWS Access Key"),
                        (PATTERN_MAC_USER_PATH, "macOS User Path"),
                        (PATTERN_LINUX_HOME_PATH, "Linux Home Path"),
                        (PATTERN_CONFLICT_MARKER, "Merge Conflict Marker"),
                    ]:
                        match = pat.search(line)
                        if match:
                            violations.append(
                                f"{rel_path}:{line_num} contains potential {name}: {match.group(0)}"
                            )

                    # Check for non-synthetic email addresses
                    for em in PATTERN_EMAIL.finditer(line):
                        raw_email = em.group(0).lower()
                        email_domain = raw_email.split("@", 1)[1]
                        if email_domain in ALLOWED_EMAIL_DOMAINS or raw_email in ALLOWED_EMAIL_EXACT:
                            continue
                        violations.append(
                            f"{rel_path}:{line_num} contains non-synthetic email address: {em.group(0)}"
                        )

        self.assertEqual(
            violations,
            [],
            f"Hygiene violations found:\n" + "\n".join(violations),
        )

    def test_email_allowlist_rejects_lookalike_domains(self):
        """Synthetic and attribution mailboxes are allowed; lookalike domains are not."""
        allowed = [
            "t3-code@bots.invalid",
            "someone@example.test",
            "someone@example.invalid",
            "noreply@github.com",
            "4242+deji@users.noreply.github.com",
            "noreply@anthropic.com",
        ]
        rejected = [
            "bot@bots.example",
            "someone@github.com",
            "someone@" + "anthropic.com",
        ]

        def is_allowed(address):
            raw = address.lower()
            domain = raw.split("@", 1)[1]
            return domain in ALLOWED_EMAIL_DOMAINS or raw in ALLOWED_EMAIL_EXACT

        for address in allowed:
            self.assertTrue(is_allowed(address), f"Expected allowlisted mailbox: {address}")
        for address in rejected:
            self.assertFalse(is_allowed(address), f"Expected rejected lookalike mailbox: {address}")

    def test_git_hooks_block_secrets_binaries_and_bad_messages(self):
        """Verify .githooks/pre-commit, commit-msg, and pre-push exist, are executable, and block bad commits."""
        for hook_name in ("pre-commit", "commit-msg", "pre-push"):
            hook_path = os.path.join(self.repo_root, ".githooks", hook_name)
            self.assertTrue(os.path.isfile(hook_path), f"Missing git hook: {hook_name}")
            self.assertTrue(os.access(hook_path, os.X_OK), f"Git hook is not executable: {hook_name}")

        pre_commit_src = os.path.join(self.repo_root, ".githooks", "pre-commit")
        commit_msg_src = os.path.join(self.repo_root, ".githooks", "commit-msg")
        pre_push_src = os.path.join(self.repo_root, ".githooks", "pre-push")

        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(["git", "init", "-q"], cwd=tmpdir, check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=tmpdir, check=True)
            subprocess.run(["git", "config", "user.email", "user@example.com"], cwd=tmpdir, check=True)

            hooks_dir = os.path.join(tmpdir, ".githooks")
            os.makedirs(hooks_dir, exist_ok=True)
            shutil.copy2(pre_commit_src, os.path.join(hooks_dir, "pre-commit"))
            shutil.copy2(commit_msg_src, os.path.join(hooks_dir, "commit-msg"))
            shutil.copy2(pre_push_src, os.path.join(hooks_dir, "pre-push"))
            # The kit hooks read .agent-workflow.conf (data only) for UI gates,
            # size limits, and extra pre-commit excludes; repository-owned checks
            # live in .githooks/pre-commit.d/. Both must exist in the fixture.
            shutil.copy2(
                os.path.join(self.repo_root, ".agent-workflow.conf"),
                os.path.join(tmpdir, ".agent-workflow.conf"),
            )
            pre_commit_d_src = os.path.join(self.repo_root, ".githooks", "pre-commit.d")
            if os.path.isdir(pre_commit_d_src):
                shutil.copytree(pre_commit_d_src, os.path.join(hooks_dir, "pre-commit.d"))
            pre_push_d_src = os.path.join(self.repo_root, ".githooks", "pre-push.d")
            if os.path.isdir(pre_push_d_src):
                shutil.copytree(pre_push_d_src, os.path.join(hooks_dir, "pre-push.d"))
            # The d/ scripts call the shared forbidden-name checker through the
            # repo root, so it must exist in the fixture too.
            checker_src = os.path.join(self.repo_root, "scripts", "check-repo-forbidden-names.sh")
            if os.path.isfile(checker_src):
                os.makedirs(os.path.join(tmpdir, "scripts"), exist_ok=True)
                shutil.copy2(checker_src, os.path.join(tmpdir, "scripts", "check-repo-forbidden-names.sh"))
            subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=tmpdir, check=True)

            # 1. Clean file + synthetic email passes both pre-commit and commit-msg
            clean_file = os.path.join(tmpdir, "clean.txt")
            with open(clean_file, "w", encoding="utf-8") as fh:
                fh.write("Safe content with user@example.com\n")
            subprocess.run(["git", "add", "clean.txt"], cwd=tmpdir, check=True)
            res = subprocess.run(
                ["git", "commit", "-m", "Initial clean commit by user@example.com"],
                cwd=tmpdir,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Clean commit should succeed: {res.stderr}")
            clean_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmpdir, text=True).strip()

            # 2. Nested forbidden file with spaces & uppercase (sub dir/CONFIG.JSON) is blocked
            os.makedirs(os.path.join(tmpdir, "sub dir"), exist_ok=True)
            nested_cfg = os.path.join(tmpdir, "sub dir", "CONFIG.JSON")
            with open(nested_cfg, "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            subprocess.run(["git", "add", "-f", "sub dir/CONFIG.JSON"], cwd=tmpdir, check=True)
            res = subprocess.run(["sh", ".githooks/pre-commit"], cwd=tmpdir, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0, "Nested sub dir/CONFIG.JSON must be blocked by pre-commit")
            subprocess.run(["git", "reset", "-q", "HEAD"], cwd=tmpdir, check=True)
            os.remove(nested_cfg)

            # 2b. The shared forbidden-name checker is wired into pre-commit.d:
            # a nested log file is refused at commit time, not just push time.
            os.makedirs(os.path.join(tmpdir, "logs"), exist_ok=True)
            log_file = os.path.join(tmpdir, "logs", "run.LOG")
            with open(log_file, "w", encoding="utf-8") as fh:
                fh.write("capture\n")
            subprocess.run(["git", "add", "-f", "logs/run.LOG"], cwd=tmpdir, check=True)
            res = subprocess.run(["sh", ".githooks/pre-commit"], cwd=tmpdir, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0, "logs/run.LOG must be blocked by pre-commit.d/10-repo-hygiene")
            self.assertIn("forbidden", res.stderr, f"pre-commit should say why logs/run.LOG was refused: {res.stderr}")
            subprocess.run(["git", "reset", "-q", "HEAD"], cwd=tmpdir, check=True)
            os.remove(log_file)

            # 3. Forbidden binary with spaces & uppercase (Demo Build.APK) is blocked
            apk_file = os.path.join(tmpdir, "Demo Build.APK")
            with open(apk_file, "wb") as fh:
                fh.write(b"PK\x03\x04fake-apk")
            subprocess.run(["git", "add", "-f", "Demo Build.APK"], cwd=tmpdir, check=True)
            res = subprocess.run(["sh", ".githooks/pre-commit"], cwd=tmpdir, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0, "APK binary must be blocked by pre-commit")
            subprocess.run(["git", "reset", "-q", "HEAD"], cwd=tmpdir, check=True)
            os.remove(apk_file)

            # 4. Leaked fine-grained GitHub PAT, leading '+', PEM key, macOS user path, real email, or conflict marker is blocked
            bad_payloads = [
                "token = github_pat_" + ("A" * 24) + "\n",
                "+ghp_" + ("C" * 32) + "\n",
                "-----BEGIN " + "PRIVATE KEY-----\n",
                "path = /" + "Users" + "/alice/secret\n",
                "contact = alice.personal@gmail.com\n",
                "contact = alice@gmail.com.example.com\n",
                "<" * 7 + " HEAD\nconflict\n" + ">" * 7 + " branch\n",
            ]
            for payload in bad_payloads:
                with open(clean_file, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                subprocess.run(["git", "add", "clean.txt"], cwd=tmpdir, check=True)
                res = subprocess.run(["sh", ".githooks/pre-commit"], cwd=tmpdir, capture_output=True, text=True)
                self.assertNotEqual(
                    res.returncode,
                    0,
                    f"Payload should have been blocked by pre-commit: {payload.strip()}",
                )
                subprocess.run(["git", "checkout", "--", "clean.txt"], cwd=tmpdir, check=True)

            # 5. Commit message or Markdown heading (## [PLAN]) containing a leaked path or real email is blocked by commit-msg
            msg_file = os.path.join(tmpdir, "COMMIT_EDITMSG")
            for bad_msg in [
                "Fix path /" + "Users" + "/alice/project",
                "## [PLAN] Leak on heading /" + "Users" + "/alice/project",
                "Token ghp_" + ("B" * 32),
                "Signed-off-by: Real Person <real.person@gmail.com>",
            ]:
                with open(msg_file, "w", encoding="utf-8") as fh:
                    fh.write(bad_msg + "\n")
                res = subprocess.run(
                    ["sh", ".githooks/commit-msg", msg_file],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(
                    res.returncode,
                    0,
                    f"Commit message should have been blocked by commit-msg: {bad_msg}",
                )

            # 6. pre-push inspects stdin ref range and blocks a --no-verify commit containing a secret
            with open(clean_file, "w", encoding="utf-8") as fh:
                fh.write("bypassed = github_pat_" + ("D" * 24) + "\n")
            subprocess.run(["git", "add", "clean.txt"], cwd=tmpdir, check=True)
            subprocess.run(["git", "commit", "--no-verify", "-m", "Bypassed commit #1"], cwd=tmpdir, check=True)
            bad_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmpdir, text=True).strip()
            # Even if working tree is reverted in a subsequent commit, pre-push scans the pushed range
            stdin_line = f"refs/heads/main {bad_oid} refs/heads/main {clean_oid}\n"
            res = subprocess.run(
                ["sh", ".githooks/pre-push"],
                cwd=tmpdir,
                input=stdin_line,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0, "pre-push must block a pushed commit range containing a secret")
            subprocess.run(["git", "reset", "--hard", clean_oid], cwd=tmpdir, check=True)

            # 6b. pre-push.d/10-repo-hygiene catches a --no-verify commit that
            # adds a forbidden name the kit's own pre-push list does not ban.
            os.makedirs(os.path.join(tmpdir, "nested"), exist_ok=True)
            push_cfg = os.path.join(tmpdir, "nested", "Config.JSON")
            with open(push_cfg, "w", encoding="utf-8") as fh:
                fh.write("{}\n")
            subprocess.run(["git", "add", "-f", "nested/Config.JSON"], cwd=tmpdir, check=True)
            subprocess.run(["git", "commit", "--no-verify", "-m", "Bypassed config commit"], cwd=tmpdir, check=True)
            push_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmpdir, text=True).strip()
            push_stdin = f"refs/heads/main {push_oid} refs/heads/main {clean_oid}\n"
            res = subprocess.run(
                ["sh", ".githooks/pre-push"],
                cwd=tmpdir,
                input=push_stdin,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0, "pre-push must block a pushed --no-verify commit adding nested/Config.JSON")
            self.assertIn(
                "10-repo-hygiene",
                res.stderr,
                f"pre-push refusal should name the repo-hygiene extension: {res.stderr}",
            )
            self.assertIn(
                "nested/Config.JSON",
                res.stderr,
                f"pre-push refusal should name the forbidden path it matched: {res.stderr}",
            )
            # A new-branch push (all-zero remote oid) is checked too, and a
            # branch delete (all-zero local oid) pushes no content.
            zero = "0" * 40
            res = subprocess.run(
                ["sh", ".githooks/pre-push.d/10-repo-hygiene"],
                cwd=tmpdir,
                input=f"refs/heads/topic {push_oid} refs/heads/topic {zero}\n",
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0, "a new-branch push must be checked by pre-push.d")
            self.assertIn("nested/Config.JSON", res.stderr, res.stderr)
            res = subprocess.run(
                ["sh", ".githooks/pre-push.d/10-repo-hygiene"],
                cwd=tmpdir,
                input=f"(delete) {zero} refs/heads/topic {push_oid}\n",
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"a branch delete pushes no content: {res.stderr}")
            # A forbidden file slipped into a merge commit is checked too
            # (diff-tree needs -c, or merges list no paths at all).
            subprocess.run(["git", "reset", "-q", "--hard", clean_oid], cwd=tmpdir, check=True)
            subprocess.run(["git", "checkout", "-q", "-b", "merge-side"], cwd=tmpdir, check=True)
            with open(os.path.join(tmpdir, "side.txt"), "w", encoding="utf-8") as fh:
                fh.write("side\n")
            subprocess.run(["git", "add", "side.txt"], cwd=tmpdir, check=True)
            subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "Side commit"], cwd=tmpdir, check=True)
            subprocess.run(["git", "checkout", "-q", "-"], cwd=tmpdir, check=True)
            with open(os.path.join(tmpdir, "main.txt"), "w", encoding="utf-8") as fh:
                fh.write("main\n")
            subprocess.run(["git", "add", "main.txt"], cwd=tmpdir, check=True)
            subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "Main commit"], cwd=tmpdir, check=True)
            subprocess.run(["git", "merge", "-q", "--no-commit", "--no-ff", "merge-side"], cwd=tmpdir, check=True)
            os.makedirs(os.path.join(tmpdir, "nested"), exist_ok=True)
            with open(os.path.join(tmpdir, "nested", "config.yml"), "w", encoding="utf-8") as fh:
                fh.write("x: 1\n")
            subprocess.run(["git", "add", "-f", "nested/config.yml"], cwd=tmpdir, check=True)
            subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "Merge with a config"], cwd=tmpdir, check=True)
            merge_oid = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmpdir, text=True).strip()
            res = subprocess.run(
                ["sh", ".githooks/pre-push.d/10-repo-hygiene"],
                cwd=tmpdir,
                input=f"refs/heads/main {merge_oid} refs/heads/main {clean_oid}\n",
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0, "pre-push.d must check paths added in a merge commit")
            self.assertIn("nested/config.yml", res.stderr, res.stderr)
            subprocess.run(["git", "reset", "--hard", clean_oid], cwd=tmpdir, check=True)

            # 6. When AWK_REQUIRE_ISSUE_REF=1 (or origin is set), commit-msg blocks messages without #<issue-number>
            with open(msg_file, "w", encoding="utf-8") as fh:
                fh.write("Add foreground polling without issue reference\n")
            env_with_req = os.environ.copy()
            env_with_req["AWK_REQUIRE_ISSUE_REF"] = "1"
            res = subprocess.run(
                ["sh", ".githooks/commit-msg", msg_file],
                cwd=tmpdir,
                env=env_with_req,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(
                res.returncode,
                0,
                "Commit message without #<issue> should be blocked when AWK_REQUIRE_ISSUE_REF=1",
            )

            with open(msg_file, "w", encoding="utf-8") as fh:
                fh.write("Add foreground polling (Refs #1)\n")
            res = subprocess.run(
                ["sh", ".githooks/commit-msg", msg_file],
                cwd=tmpdir,
                env=env_with_req,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                res.returncode,
                0,
                f"Commit message with #1 should pass when AWK_REQUIRE_ISSUE_REF=1: {res.stderr}",
            )

            # A message that only starts with "Merge " is not a real Git merge.
            # Without MERGE_HEAD the UI commit must still be rejected until a
            # before-shot receipt exists.
            ui_dir = os.path.join(tmpdir, "app", "src", "main", "java", "com", "aiquotamonitor", "ui")
            os.makedirs(ui_dir, exist_ok=True)
            with open(os.path.join(ui_dir, "Merged.kt"), "w", encoding="utf-8") as fh:
                fh.write("fun merged() = 1\n")
            subprocess.run(["git", "add", "app"], cwd=tmpdir, check=True)
            with open(msg_file, "w", encoding="utf-8") as fh:
                fh.write("Merge branch 'deji/issue-4-widget-buckets'\n")
            res = subprocess.run(
                ["sh", ".githooks/commit-msg", msg_file],
                cwd=tmpdir,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(
                res.returncode,
                0,
                "A message starting with 'Merge ' is not a real merge and must not bypass the UI receipt check",
            )

            # With MERGE_HEAD present, the same commit is a real Git merge and is exempt.
            git_dir = subprocess.check_output(
                ["git", "rev-parse", "--git-dir"], cwd=tmpdir, text=True
            ).strip()
            merge_head = os.path.join(tmpdir, git_dir, "MERGE_HEAD")
            with open(merge_head, "w", encoding="utf-8") as fh:
                fh.write(clean_oid + "\n")
            res = subprocess.run(
                ["sh", ".githooks/commit-msg", msg_file],
                cwd=tmpdir,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Merge commit should not require a before shot: {res.stderr}")
            os.remove(merge_head)
            subprocess.run(["git", "reset", "-q", "HEAD"], cwd=tmpdir, check=True)

    def test_learnings_and_docs_sync_gate(self):
        """Ensure living documentation, skills, and defect-to-lessons cross-references stay in sync."""
        required_files = [
            "AGENTS.md",
            "README.md",
            "docs/plan.md",
            "docs/providers.md",
            "docs/lessons.md",
            "docs/bugs/index.md",
            "docs/status.md",
            "docs/workers.md",
            ".agents/skills/orca-quota-engineering/SKILL.md",
            "scripts/verify-all.sh",
            "scripts/review-plan-and-code.sh",
            "scripts/gh-issue-workflow.sh",
            "scripts/deploy-pixel8pro.sh",
            "scripts/agent-commit.sh",
            "scripts/check-title.sh",
            "scripts/test-workflow.sh",
            ".github/pull_request_template.md",
            ".github/workflows/title-check.yml",
        ]
        for rel in required_files:
            path = os.path.join(self.repo_root, rel)
            self.assertTrue(os.path.isfile(path), f"Missing required doc/skill/script file: {rel}")
            self.assertGreater(os.path.getsize(path), 0, f"Required file is empty: {rel}")

        for rel_script in (
            "scripts/gh-issue-workflow.sh",
            "scripts/review-plan-and-code.sh",
            "scripts/deploy-pixel8pro.sh",
            "scripts/agent-commit.sh",
            "scripts/check-title.sh",
            "scripts/test-workflow.sh",
            "scripts/check-repo-forbidden-names.sh",
            ".githooks/pre-commit.d/10-repo-hygiene",
            ".githooks/pre-push.d/10-repo-hygiene",
        ):
            script_path = os.path.join(self.repo_root, rel_script)
            self.assertTrue(os.access(script_path, os.X_OK), f"{rel_script} must be executable")

        bugs_path = os.path.join(self.repo_root, "docs/bugs/index.md")
        lessons_path = os.path.join(self.repo_root, "docs/lessons.md")
        with open(bugs_path, "r", encoding="utf-8") as fh:
            bugs_text = fh.read()
        with open(lessons_path, "r", encoding="utf-8") as fh:
            lessons_text = fh.read()

        bug_ids = re.findall(r"\|\s*\*\*([A-Z]+-[A-Z0-9]+)", bugs_text)
        self.assertTrue(len(bug_ids) > 0, "Expected defect IDs in docs/bugs/index.md")
        missing = [bid for bid in bug_ids if bid not in lessons_text]
        self.assertEqual(
            missing,
            [],
            f"Defect IDs in docs/bugs/index.md missing from docs/lessons.md: {missing}",
        )

    def test_architectural_and_code_lint_rules(self):
        """Enforce project-specific static lint rules (AQM-LINT-001 through AQM-LINT-007)."""
        # AQM-LINT-001: Zero WebViews allowed in app/src/main
        app_main = os.path.join(self.repo_root, "app", "src", "main")
        for root, _, files in os.walk(app_main):
            for f in files:
                if not f.endswith((".kt", ".xml")):
                    continue
                full_path = os.path.join(root, f)
                with open(full_path, "r", encoding="utf-8") as fh:
                    text = fh.read()
                self.assertNotIn("android.webkit.WebView", text, f"AQM-LINT-001: WebView forbidden in {f}")
                self.assertNotIn("<WebView", text, f"AQM-LINT-001: <WebView> forbidden in {f}")

        # AQM-LINT-002: Android Lint config (app/lint.xml) must enforce MutatingSharedPrefs & CommitPrefEdits as error
        lint_xml_path = os.path.join(self.repo_root, "app", "lint.xml")
        self.assertTrue(os.path.isfile(lint_xml_path), "AQM-LINT-002: Missing app/lint.xml")
        with open(lint_xml_path, "r", encoding="utf-8") as fh:
            lint_xml = fh.read()
        self.assertIn('id="MutatingSharedPrefs" severity="error"', lint_xml)
        self.assertIn('id="CommitPrefEdits" severity="error"', lint_xml)

        # AQM-LINT-003: PreferencesStore.kt must check prefs.contains(KEY_HIDDEN_BUCKETS) and return defensive HashSet copies
        prefs_kt_path = os.path.join(
            self.repo_root, "app", "src", "main", "java", "com", "aiquotamonitor", "data", "local", "PreferencesStore.kt"
        )
        with open(prefs_kt_path, "r", encoding="utf-8") as fh:
            prefs_kt = fh.read()
        self.assertIn("prefs.contains(KEY_HIDDEN_BUCKETS)", prefs_kt, "AQM-LINT-003: Must distinguish unset vs emptySet()")
        self.assertIn("HashSet(", prefs_kt, "AQM-LINT-003: Must use defensive HashSet copies for StringSet preferences")

        # AQM-LINT-004: ConnectionSettingsForm.kt must never key remember(...) on the whole composite `settings` object
        form_kt_path = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "ui",
            "components",
            "ConnectionSettingsForm.kt",
        )
        with open(form_kt_path, "r", encoding="utf-8") as fh:
            form_kt = fh.read()
        self.assertIsNone(
            re.search(r"\bremember\s*\(\s*settings\s*\)", form_kt),
            "AQM-LINT-004: Do not key remember(settings) on the whole SyncSettings object in ConnectionSettingsForm.kt",
        )

        # AQM-LINT-005: QuotaRepositoryImpl.kt must never persist SeedData.sampleSnapshot into saveCachedSnapshot
        repo_kt_path = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "data",
            "repository",
            "QuotaRepositoryImpl.kt",
        )
        with open(repo_kt_path, "r", encoding="utf-8") as fh:
            repo_kt = fh.read()
        self.assertIsNone(
            re.search(r"saveCachedSnapshot\s*\(\s*SeedData", repo_kt),
            "AQM-LINT-005: Never persist SeedData to cached_snapshot preferences",
        )

        # AQM-LINT-006: BurnVelocityChart.kt must never substitute 100.0 for missing bucket history points
        chart_kt_path = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "ui",
            "components",
            "BurnVelocityChart.kt",
        )
        with open(chart_kt_path, "r", encoding="utf-8") as fh:
            chart_kt = fh.read()
        self.assertIsNone(
            re.search(r"\?:\s*100\.0", chart_kt),
            "AQM-LINT-006: Never default missing history points to 100.0 in BurnVelocityChart.kt",
        )

        # AQM-LINT-007: .github/workflows/release.yml must build both assembleDebug and assembleRelease
        release_yml_path = os.path.join(self.repo_root, ".github", "workflows", "release.yml")
        with open(release_yml_path, "r", encoding="utf-8") as fh:
            release_yml = fh.read()
        self.assertIn("assembleDebug", release_yml, "AQM-LINT-007: release.yml must run assembleDebug")
        self.assertIn("assembleRelease", release_yml, "AQM-LINT-007: release.yml must run assembleRelease")

        # AQM-LINT-008: ModelFilterSheet.kt must not call onToggleBucket inside the pin action before onSetPinnedBucket
        filter_sheet_path = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "ui",
            "components",
            "ModelFilterSheet.kt",
        )
        with open(filter_sheet_path, "r", encoding="utf-8") as fh:
            filter_sheet_kt = fh.read()
        self.assertIsNone(
            re.search(r"onToggleBucket\s*\([^)]+\)\s*\n\s*onSetPinnedBucket", filter_sheet_kt),
            "AQM-LINT-008: Never call onToggleBucket before onSetPinnedBucket (setPinnedBucket unhides atomically under settingsMutex)",
        )

        # AQM-LINT-009: app/lint.xml must enforce IconXmlAndPng, IconLocation, and MipmapIcons as error
        self.assertIn('id="IconXmlAndPng" severity="error"', lint_xml, "AQM-LINT-009: Missing IconXmlAndPng error in app/lint.xml")
        self.assertIn('id="IconLocation" severity="error"', lint_xml, "AQM-LINT-009: Missing IconLocation error in app/lint.xml")
        self.assertIn('id="MipmapIcons" severity="error"', lint_xml, "AQM-LINT-009: Missing MipmapIcons error in app/lint.xml")

        # AQM-LINT-010: deploy targeting is checked by behaviour, not by grepping the script:
        # collector/tests/test_deploy_scripts.py::DeployTargetingTest (issue #38).

        # AQM-LINT-011: every ModalBottomSheet with a scrollable body must pin its chrome and
        # route the bounded scroller through SheetScrollGuard (never verticalScroll on the
        # root content child). See APP-UX3.
        components_dir = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "ui",
            "components",
        )
        root_vertical_scroll = re.compile(r"fillMaxWidth\(\)\s*\n\s*\.verticalScroll\(")
        guard_before_scroll = re.compile(
            r"\.sheetContentNestedScroll\(sheetState, scrollState\)\s*\n\s*\.verticalScroll\(scrollState\)"
        )
        for sheet_name in ("ModelFilterSheet.kt", "SyncHubSheet.kt", "BucketDetailSheet.kt"):
            sheet_path = os.path.join(components_dir, sheet_name)
            with open(sheet_path, "r", encoding="utf-8") as fh:
                sheet_kt = fh.read()
            self.assertIsNone(
                root_vertical_scroll.search(sheet_kt),
                f"AQM-LINT-011: {sheet_name} must not put verticalScroll on the root ModalBottomSheet content child",
            )
            self.assertIn(
                "weight(1f, fill = false)",
                sheet_kt,
                f"AQM-LINT-011: {sheet_name} must bound its scroll body with weight(1f, fill = false)",
            )
            self.assertRegex(
                sheet_kt,
                guard_before_scroll,
                f"AQM-LINT-011: {sheet_name} must apply sheetContentNestedScroll immediately before verticalScroll",
            )

        # AQM-LINT-012: emulator UI evidence must be attached to the GitHub testing comment
        workflow_path = os.path.join(self.repo_root, "scripts", "gh-issue-workflow.sh")
        with open(workflow_path, "r", encoding="utf-8") as fh:
            workflow_sh = fh.read()
        self.assertIn("--attach", workflow_sh, "AQM-LINT-012: testing comments must be able to attach screenshots")
        self.assertIn("before-shot", workflow_sh, "AQM-LINT-012: UI commits require a before screenshot")
        self.assertIn("UI evidence: before-and-after", workflow_sh, "AQM-LINT-012: the plan decides whether a before shot is required")
        self.assertIn(
            "No emulator UI was exercised.",
            workflow_sh,
            "AQM-LINT-012: collector-only testing comments need an explicit opt-out",
        )

        # AQM-LINT-014: provider identity hex values live only in ui/theme/Color.kt
        provider_hexes = ("A78BFA", "F472B6", "5DC3F0", "F08A5D", "38BDF8", "22D3EE")
        color_kt_path = os.path.join(
            app_main,
            "java",
            "com",
            "aiquotamonitor",
            "ui",
            "theme",
            "Color.kt",
        )
        for root, _, files in os.walk(app_main):
            for f in files:
                if not f.endswith(".kt"):
                    continue
                full_path = os.path.join(root, f)
                if os.path.abspath(full_path) == os.path.abspath(color_kt_path):
                    continue
                rel_path = os.path.relpath(full_path, self.repo_root)
                with open(full_path, "r", encoding="utf-8") as fh:
                    code = fh.read().upper()
                for hex_value in provider_hexes:
                    self.assertNotIn(
                        hex_value,
                        code,
                        f"AQM-LINT-014: provider hex {hex_value} must appear only in ui/theme/Color.kt ({rel_path})",
                    )

    def test_widget_layout_child_cap_and_compact_fill(self):
        """AQM-LINT-013: Glance's 10-child Column cap and full-height 2x2 bento cells."""
        widget_dir = os.path.join(
            self.repo_root,
            "app",
            "src",
            "main",
            "java",
            "com",
            "aiquotamonitor",
            "widget",
        )
        with open(os.path.join(widget_dir, "QuotaWideWidget.kt"), "r", encoding="utf-8") as fh:
            wide_kt = fh.read()
        with open(os.path.join(widget_dir, "QuotaCompactWidget.kt"), "r", encoding="utf-8") as fh:
            compact_kt = fh.read()

        # AQM-LINT-013: ProviderDeckColumn's Column caps direct children at 10 in
        # RemoteViews. Every bucket must be exactly one child, so group.items.forEach
        # may not emit a bare sibling Spacer next to WideBucketBlock.
        bucket_loop = re.search(r"group\.items\.forEach\s*\{(?P<body>[^}]*)\}", wide_kt)
        self.assertIsNotNone(
            bucket_loop,
            "AQM-LINT-013: QuotaWideWidget must iterate group.items to build the deck",
        )
        loop_body = bucket_loop.group("body")
        self.assertIn(
            "WideBucketBlock(",
            loop_body,
            "AQM-LINT-013: every wide-deck bucket must render through WideBucketBlock",
        )
        self.assertNotIn(
            "Spacer(",
            loop_body,
            "AQM-LINT-013: never emit bare sibling Spacers inside group.items.forEach (Glance 10-child cap)",
        )

        # WideBucketBlock must itself be a single root Column so a bucket contributes
        # exactly one direct child (title + 5 buckets + breakdown + lease stays <= 9).
        block_start = wide_kt.index("private fun WideBucketBlock(")
        block_end = wide_kt.index("private fun ProductBreakdownBlock(")
        bucket_block = wide_kt[block_start:block_end]
        self.assertIn(
            "Column(modifier = GlanceModifier.fillMaxWidth().padding(top = ",
            bucket_block,
            "AQM-LINT-013: WideBucketBlock must wrap its rows in one root Column",
        )
        self.assertNotRegex(
            bucket_block,
            r"\n    Spacer\(",
            "AQM-LINT-013: WideBucketBlock must not emit a top-level sibling Spacer",
        )
        self.assertNotRegex(
            bucket_block,
            r"\n    Image\(",
            "AQM-LINT-013: WideBucketBlock must not emit a top-level sibling Image",
        )
        self.assertIn(
            "take(3)",
            wide_kt,
            "AQM-LINT-013: the Grok product breakdown is capped at the top 3 contributors",
        )

        # AQM-LINT-013: every 2x2 bento cell must expand to the full tile height.
        self.assertEqual(
            4,
            compact_kt.count("GlanceModifier.defaultWeight().fillMaxHeight()"),
            "AQM-LINT-013: all four compact bento cells must use defaultWeight().fillMaxHeight()",
        )

    def test_testing_comment_attaches_emulator_screenshots(self):
        """AQM-LINT-012: emulator evidence is uploaded to the issue and is not committed."""
        import struct
        import zlib

        def tiny_png():
            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            raw = zlib.compress(b"\x00\xff\x00\x00")
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")

        script = os.path.join(self.repo_root, "scripts", "gh-issue-workflow.sh")
        with tempfile.TemporaryDirectory() as tmp:
            shot = os.path.join(tmp, "device-serial-must-not-leak.png")
            with open(shot, "wb") as fh:
                fh.write(tiny_png())
            inside = os.path.join(self.repo_root, ".screenshot-must-not-be-committed.png")
            log = os.path.join(tmp, "gh-args.txt")
            fake_bin = os.path.join(tmp, "bin")
            os.makedirs(fake_bin)
            fake_gh = os.path.join(fake_bin, "gh")
            with open(fake_gh, "w", encoding="utf-8") as fh:
                fh.write(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"issue\" ] && [ \"$2\" = \"comment\" ]; then\n"
                    "  printf '%s\\n' \"$@\" >> \"$GH_LOG\"\n"
                    "  printf '\\n---\\n' >> \"$GH_LOG\"\n"
                    "fi\n"
                    "exit 0\n"
                )
            os.chmod(fake_gh, 0o755)
            evidence_root = os.path.join(tmp, "evidence-repo")
            os.makedirs(evidence_root)
            shutil.copy2(
                os.path.join(self.repo_root, ".agent-workflow.conf"),
                os.path.join(evidence_root, ".agent-workflow.conf"),
            )
            env = os.environ.copy()
            env["PATH"] = fake_bin + os.pathsep + env.get("PATH", "")
            env["GH_LOG"] = log
            env["AWK_UI_EVIDENCE_ROOT"] = evidence_root

            def run(args):
                return subprocess.run(
                    ["bash", script, *args],
                    cwd=self.repo_root,
                    env=env,
                    capture_output=True,
                    text=True,
                )

            missing = run(["comment", "7", "testing", "Checked the emulator drawer.",
                           "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high"])
            self.assertNotEqual(missing.returncode, 0, missing.stdout + missing.stderr)
            self.assertIn("before-shot", missing.stderr)
            self.assertFalse(os.path.exists(log), "gh must not be called when the screenshot is missing")

            bare_plan = run(["comment", "7", "plan", "Verify later on the emulator.",
                             "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high"])
            self.assertNotEqual(bare_plan.returncode, 0, bare_plan.stderr)
            self.assertIn("UI evidence:", bare_plan.stderr)

            planned = run([
                "comment", "7", "plan",
                kit_plan_body("Verify later on the emulator.\n\nUI evidence: none"),
                "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high",
            ])
            self.assertEqual(planned.returncode, 0, planned.stderr)
            os.remove(log)

            # The stub gh does not serve issue comments, so hand the plan text to
            # the script the way a readable plan comment would.
            env["AWK_UI_EVIDENCE_PLAN"] = "UI evidence: none\n"
            opted_out = run(["comment", "7", "testing", "No emulator UI was exercised.",
                             "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high"])
            self.assertEqual(opted_out.returncode, 0, opted_out.stderr)
            with open(log, encoding="utf-8") as fh:
                self.assertIn("## [TESTING]", fh.read())

            os.remove(log)
            subprocess.run(["git", "init", "-q"], cwd=evidence_root, check=True)
            subprocess.run(["git", "config", "user.email", "user@example.com"], cwd=evidence_root, check=True)
            subprocess.run(["git", "config", "user.name", "Test User"], cwd=evidence_root, check=True)
            with open(os.path.join(evidence_root, "README"), "w", encoding="utf-8") as fh:
                fh.write("base\n")
            subprocess.run(["git", "add", "README"], cwd=evidence_root, check=True)
            subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "base"], cwd=evidence_root, check=True)
            subprocess.run(["git", "branch", "-M", "main"], cwd=evidence_root, check=True)
            env["AWK_UI_EVIDENCE_PLAN"] = "UI evidence: before-and-after\n"
            registered = run(["before-shot", "7", "--attach", shot + "#Before: inner disc"])
            self.assertEqual(registered.returncode, 0, registered.stdout + registered.stderr)

            # A before-and-after plan enforces evidence unconditionally, even when the
            # testing body never mentions the emulator or asks for the collector-only opt-out.
            no_attach = run(["comment", "7", "testing", "All checks passed.",
                             "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high"])
            self.assertNotEqual(no_attach.returncode, 0, no_attach.stderr)
            self.assertIn("Before", no_attach.stderr)
            statement_only = run(["comment", "7", "testing", "No emulator UI was exercised.",
                                  "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high"])
            self.assertNotEqual(statement_only.returncode, 0, statement_only.stderr)
            self.assertIn("opt-out is not permitted", statement_only.stderr)
            self.assertFalse(os.path.exists(log), "gh must not post a testing comment without both screenshots")

            ui_dir = os.path.join(evidence_root, "app", "src", "main", "java", "com", "aiquotamonitor", "ui")
            os.makedirs(ui_dir)
            with open(os.path.join(ui_dir, "Example.kt"), "w", encoding="utf-8") as fh:
                fh.write("fun changed() = 1\n")
            subprocess.run(["git", "checkout", "-q", "-b", "change"], cwd=evidence_root, check=True)
            subprocess.run(["git", "add", "app"], cwd=evidence_root, check=True)
            subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "UI edit #7"], cwd=evidence_root, check=True)
            late = run(["before-shot", "7", "--attach", shot + "#Before: inner disc"])
            self.assertNotEqual(late.returncode, 0, late.stderr)
            self.assertIn("already differ", late.stderr)
            subprocess.run(["git", "checkout", "-q", "main"], cwd=evidence_root, check=True)
            ui_dir = os.path.join(evidence_root, "app", "src", "main", "java", "com", "aiquotamonitor", "ui")
            os.makedirs(ui_dir, exist_ok=True)
            untracked = os.path.join(ui_dir, "Untracked.kt")
            with open(untracked, "w", encoding="utf-8") as fh:
                fh.write("fun untracked() = 1\n")
            untracked_shot = run(["before-shot", "7", "--attach", shot + "#Before: inner disc"])
            self.assertNotEqual(untracked_shot.returncode, 0, untracked_shot.stderr)
            self.assertIn("already differ", untracked_shot.stderr)
            os.remove(untracked)
            with open(os.path.join(ui_dir, "Pending.kt"), "w", encoding="utf-8") as fh:
                fh.write("fun pending() = 1\n")
            subprocess.run(["git", "add", "app"], cwd=evidence_root, check=True)
            msg_file = os.path.join(tmp, "COMMIT_EDITMSG")
            with open(msg_file, "w", encoding="utf-8") as fh:
                fh.write("Change the sheet #7\n")
            hook = os.path.join(self.repo_root, ".githooks", "commit-msg")
            blocked = subprocess.run(
                ["sh", hook, msg_file], cwd=evidence_root, capture_output=True, text=True,
            )
            self.assertEqual(blocked.returncode, 0, blocked.stderr)
            receipt_file = os.path.join(evidence_root, ".agent-ui-evidence", "7", "receipt")
            with open(receipt_file, "r", encoding="utf-8") as fh:
                orig_receipt = fh.read()
            with open(receipt_file, "w", encoding="utf-8") as fh:
                fh.write(re.sub(r"^sha256=.*$", "sha256=0000", orig_receipt, flags=re.M))
            bad_sha = subprocess.run(
                ["sh", hook, msg_file], cwd=evidence_root, capture_output=True, text=True,
            )
            self.assertNotEqual(bad_sha.returncode, 0, bad_sha.stderr)
            self.assertIn("sha256", bad_sha.stderr)
            with open(receipt_file, "w", encoding="utf-8") as fh:
                fh.write(re.sub(r"^image=.*$", "image=.agent-ui-evidence/7/before.sub/evil.png", orig_receipt, flags=re.M))
            bad_img = subprocess.run(
                ["sh", hook, msg_file], cwd=evidence_root, capture_output=True, text=True,
            )
            self.assertNotEqual(bad_img.returncode, 0, bad_img.stderr)
            self.assertIn("image path", bad_img.stderr)
            os.remove(receipt_file)
            blocked = subprocess.run(
                ["sh", hook, msg_file], cwd=evidence_root, capture_output=True, text=True,
            )
            self.assertNotEqual(blocked.returncode, 0, blocked.stderr)
            self.assertIn("before screenshot", blocked.stderr)
            subprocess.run(["git", "reset", "-q", "HEAD"], cwd=evidence_root, check=True)
            os.remove(os.path.join(ui_dir, "Pending.kt"))

            only_after = run([
                "comment", "7", "testing", "Verified on the emulator.",
                "--attach", shot + "#After: full-bleed plate",
                "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high",
            ])
            self.assertNotEqual(only_after.returncode, 0, only_after.stderr)
            self.assertIn("Before", only_after.stderr)
            self.assertFalse(os.path.exists(log), "gh must not be called without both shots")

            registered_again = run(["before-shot", "7", "--attach", shot + "#Before: inner disc"])
            self.assertEqual(registered_again.returncode, 0, registered_again.stdout + registered_again.stderr)

            attached = run([
                "comment", "7", "testing", "Verified on the emulator.",
                "--attach", shot + "#After: full-bleed plate",
                "--attach", shot + "#Before: inner disc",
                "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high",
            ])
            self.assertEqual(attached.returncode, 0, attached.stderr)
            with open(log, encoding="utf-8") as fh:
                recorded = fh.read()
            self.assertLess(recorded.index("Before: inner disc"), recorded.index("After: full-bleed plate"))
            self.assertIn("emulator-evidence-2.png#Before: inner disc", recorded)
            self.assertIn("emulator-evidence-1.png#After: full-bleed plate", recorded)
            self.assertNotIn("device-serial-must-not-leak", recorded)
            self.assertNotIn(shot, recorded)
            self.assertNotIn("/Users/", recorded.split("--body", 1)[-1].split("--attach", 1)[0])

            with open(inside, "wb") as fh:
                fh.write(tiny_png())
            try:
                rejected = run([
                    "comment", "7", "testing", "Verified on the emulator.",
                    "--attach", inside + "#In repo shot",
                    "--agent", "t3-code", "--model", "gemini-4-neon", "--effort", "high",
                ])
                self.assertNotEqual(rejected.returncode, 0, rejected.stderr)
                self.assertIn("outside the repository", rejected.stderr)
            finally:
                if os.path.exists(inside):
                    os.remove(inside)


if __name__ == "__main__":
    unittest.main()
