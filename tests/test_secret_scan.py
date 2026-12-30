"""Secrets scanner rules and fail-closed behaviour.

Every "secret" below is synthetic. Values are assembled at runtime so this
file does not itself look like it contains credentials.
"""

import unittest

from kaguya.errors import SecretsDetected, SecretsScanUnavailable
from kaguya.indexer import scan_source
from kaguya.safety import require_clean_content
from kaguya.secret_scan import MAX_SCAN_BYTES, RegexSecretsScanner

from .helpers import FAKE_AWS_KEY, FixtureCase

X = "x" * 40


def flagged(text):
    return RegexSecretsScanner().scan("f", text.encode())


class ScannerRulesTest(unittest.TestCase):
    def test_likely_secrets_are_flagged(self):
        samples = {
            "private-key-block": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
            "aws-access-key-id": FAKE_AWS_KEY,
            "github-token": "ghp" + "_" + "A" * 36,
            "slack-token": "xox" + "b-" + "1234567890-abc",
            "api-key-sk": "sk" + "-ant-" + X,
            "google-api-key": "AI" + "za" + "B" * 35,
            "jwt": "ey" + "J" + "a" * 12 + ".ey" + "J" + "b" * 12 + "." + "c" * 12,
            "url-credentials": "postgres://admin:" + "hunter2pass@db.local/x",
            "quoted-secret-assignment": 'api_key = "' + "abcd1234efgh" + '"',
            "env-secret-assignment": "export OPENAI_API_KEY=" + "abcd1234efgh",
        }
        for rule, text in samples.items():
            with self.subTest(rule=rule):
                self.assertIn(rule, flagged(text))

    def test_ordinary_text_and_code_pass(self):
        for text in [
            "# Plan\nFinish the essay and email the tutor.\n",
            "password = request.form['password']\n",
            "token = tokenizer.next()\n",
            "Password: ask Sam later\n",
            "See https://example.com/docs for details\n",
            'API_KEY = os.environ["API_KEY"]\n',
            "export TOKEN=$TOKEN_FROM_KEYCHAIN\n",
        ]:
            with self.subTest(text=text):
                self.assertEqual(flagged(text), [])

    def test_documented_false_positive(self):
        """Placeholder values that look real are flagged. Accepted: fail closed."""
        self.assertIn("quoted-secret-assignment", flagged('password = "changeme123"'))

    def test_findings_never_include_matched_text(self):
        for finding in flagged(FAKE_AWS_KEY):
            self.assertNotIn("IOSFODNN7EXAMPLE", finding)

    def test_oversized_content_is_flagged(self):
        self.assertEqual(
            RegexSecretsScanner().scan("f", b"a" * (MAX_SCAN_BYTES + 1)),
            ["too-large-to-scan"],
        )


class FailClosedTest(FixtureCase):
    def test_gate_refuses_without_scanner(self):
        with self.assertRaises(SecretsScanUnavailable):
            require_clean_content("a.md", b"text", scanner=None)

    def test_gate_refuses_flagged_content(self):
        with self.assertRaises(SecretsDetected) as ctx:
            require_clean_content("a.md", FAKE_AWS_KEY.encode(), RegexSecretsScanner())
        self.assertEqual(ctx.exception.rules, ["aws-access-key-id"])

    def test_flagged_file_is_withheld(self):
        self.policy.set_secretary_mode(True)
        scan = scan_source(self.policy, self.approve_fixture().id)
        self.assertNotIn("notes/leaked.md", scan.files)
        self.assertEqual(scan.withheld["notes/leaked.md"]["rules"], ["aws-access-key-id"])

    def test_scanner_error_does_not_let_content_through(self):
        class Broken:
            def scan(self, path, content):
                raise RuntimeError("scanner crashed")

        self.policy.set_secretary_mode(True)
        source = self.approve_fixture()
        with self.assertRaises(RuntimeError):
            scan_source(self.policy, source.id, scanner=Broken())
        self.assertEqual(self.store.queue_items(), [])

    def test_unreadable_file_is_withheld(self):
        self.write("notes/locked.md", "x\n")
        (self.fixture_root / "notes/locked.md").chmod(0)
        try:
            self.policy.set_secretary_mode(True)
            scan = scan_source(self.policy, self.approve_fixture().id)
            self.assertEqual(scan.withheld["notes/locked.md"]["reason"], "unreadable")
        finally:
            (self.fixture_root / "notes/locked.md").chmod(0o600)


# Values are assembled at runtime so this file holds no literal assignment.
VALUE = "abcd" + "1234efgh"


class TokenAwareKeywordTest(unittest.TestCase):
    """Regression tests: "secretary" must not count as "secret"."""

    def test_secretary_is_not_flagged(self):
        for text in [
            'SECRETARY_MODE_ON = "' + "secretary_mode.on" + '"\n',
            'secretary = "' + "Jane_Smithers" + '"\n',
            '"secretary": "' + VALUE + '"\n',
            "secretaryName: '" + VALUE + "'\n",
            "export SECRETARY_MODE=" + VALUE + "\n",
            "SECRETARIAT_ID=" + VALUE + "\n",
        ]:
            with self.subTest(text=text):
                self.assertEqual(flagged(text), [])

    def test_prose_containing_secretary_is_not_flagged(self):
        prose = (
            "The secretary keeps the minutes. Secretary mode is off by default.\n"
            "Ask the club secretary: she will confirm the venue.\n"
            "Secretary: Jane Smithers\n"
        )
        self.assertEqual(flagged(prose), [])

    def test_other_substring_overlaps_are_not_flagged(self):
        for text in ['tokenizer = "' + VALUE + '"\n', "MONKEY_COUNT=" + VALUE + "\n",
                     "KEYBOARD_LAYOUT=" + VALUE + "\n",
                     'credentialing_body = "' + VALUE + '"\n']:
            with self.subTest(text=text):
                self.assertEqual(flagged(text), [])

    def test_genuine_terms_are_flagged(self):
        quoted = "quoted-secret-assignment"
        for name in ("secret", "secrets", "secret_key", "SECRET_KEY", "api_secret",
                     "client_secret", "clientSecret", "apiSecretKey", "password",
                     "db_password", "passwd", "credential", "credentials",
                     "access_token", "accessToken", "api_key", "api-key", "apiKey",
                     "private_key", "self.password", "--password"):
            for template in ('{n} = "{v}"\n', "{n}: '{v}'\n", '"{n}": "{v}"\n', '{n}="{v}"\n'):
                text = template.format(n=name, v=VALUE)
                with self.subTest(text=text):
                    self.assertIn(quoted, flagged(text))

    def test_password_assignments_are_flagged(self):
        for text in ['password = "' + VALUE + '"\n',
                     "PASSWORD: '" + VALUE + "'\n",
                     'login(user="sam", password="' + VALUE + '")\n',
                     '{"db": {"password": "' + VALUE + '"}}\n']:
            with self.subTest(text=text):
                self.assertIn("quoted-secret-assignment", flagged(text))

    def test_env_assignments_still_fail_closed(self):
        for name in ("SECRET", "SECRET_KEY", "API_SECRET", "STRIPE_KEY", "ACCESS_TOKEN",
                     "DB_PASSWORD", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"):
            for prefix in ("", "export "):
                text = f"{prefix}{name}={VALUE}\n"
                with self.subTest(text=text):
                    self.assertIn("env-secret-assignment", flagged(text))

    def test_shell_pwd_is_not_a_password(self):
        self.assertEqual(flagged("PWD=/Users/someone/work\n"), [])

    def test_secretary_line_next_to_real_secret_still_fails_closed(self):
        text = ('SECRETARY_MODE_ON = "secretary_mode.on"\n'
                'secret_key = "' + VALUE + '"\n')
        self.assertIn("quoted-secret-assignment", flagged(text))


class TokenSplittingTest(unittest.TestCase):
    def test_identifier_tokens(self):
        from kaguya.safety import identifier_tokens
        self.assertEqual(identifier_tokens("SECRETARY_MODE_ON"), ["secretary", "mode", "on"])
        self.assertEqual(identifier_tokens("apiSecretKey"), ["api", "secret", "key"])
        self.assertEqual(identifier_tokens("APISecret"), ["api", "secret"])
        self.assertEqual(identifier_tokens("client-secret.v2"), ["client", "secret", "v", "2"])

    def test_sensitive_identifier(self):
        from kaguya.safety import is_sensitive_identifier
        for name in ("secret", "secret_key", "api_secret", "password", "credential",
                     "access_token", "api_key", "PRIVATE_KEY", "apikey"):
            with self.subTest(name=name):
                self.assertTrue(is_sensitive_identifier(name))
        for name in ("secretary", "SECRETARY_MODE", "tokenizer", "monkey", "keyboard",
                     "secretariat", "passwordless"):
            with self.subTest(name=name):
                self.assertFalse(is_sensitive_identifier(name))

    def test_locked_name_rule_is_token_aware(self):
        from kaguya.safety import is_excluded
        for rel in ("secretary_notes.txt", "secretary-minutes.csv", "tokenizer_config.json"):
            with self.subTest(rel=rel):
                self.assertFalse(is_excluded(rel))
        for rel in ("client_secret.json", "db-password.txt", "api_key.yaml", "access_token.json"):
            with self.subTest(rel=rel):
                self.assertTrue(is_excluded(rel))
