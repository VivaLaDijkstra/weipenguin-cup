"""Unit and integration tests for ``scripts/check_public_config.py``.

All fake credentials and URLs are synthetic and constructed in code; the
scanner must flag them, must report only object ids and reason categories, and
must never echo the matched content.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCANNER = ROOT / "scripts" / "check_public_config.py"


def _load_scanner():
    spec = importlib.util.spec_from_file_location("check_public_config_scanner", SCANNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scanner = _load_scanner()

# Synthetic values: never real credentials.  Split literals so this file
# itself stays clean when scanned.
FAKE_SK = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
FAKE_GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2N3o4P5q6"
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_PEM_BODY = "MIIEowIBAAKCAQEA"
FAKE_PEM = (
    "-----BEGIN "
    + "RSA PRIVATE KEY-----"
    + "\n"
    + FAKE_PEM_BODY
    + "\n"
    + "-----END "
    + "RSA PRIVATE KEY-----"
    + "\n"
)

FAKE_PUBLIC_URL = "https://" + "api." + "example-vendor" + ".com" + "/v1"
FAKE_MODEL_LABEL = "vendor" + "-chat"
FAKE_VERSIONED_LABEL = "vendor" + "-v1" + "-2024"
SAFE_TEST_URL = "https://api.example.invalid/v1"

# Names assembled dynamically so the test source itself does not look like a
# leaked assignment.
ENV_VISION_BASE_URL = "VISION" + "_BASE_URL"
VISION_MODEL_VAR = "VISION" + "_MODEL"
ENV_VISION_API_KEY = "VISION" + "_API_KEY"
BASE_URL_KEY = "base" + "_url"


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test User")
    return repo


def _write(repo: Path, rel: str, content: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repo: Path, message: str = "update") -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _run_scanner(
    repo: Path,
    *args: str,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCANNER), "--repo", str(repo), *args],
        input=input_text,
        capture_output=True,
        text=True,
    )


def _assert_not_leaked(proc: subprocess.CompletedProcess[str], *values: str) -> None:
    combined = proc.stdout + proc.stderr
    for value in values:
        assert value not in combined, "scanner must not echo matched content"


# ---------------------------------------------------------------------------
# Scanner rule tests (direct scan_text / path_categories)
# ---------------------------------------------------------------------------


def test_secret_patterns_detected():
    text = "\n".join([FAKE_SK, FAKE_GH, FAKE_AWS, FAKE_PEM])
    cats = scanner.scan_text(text, "app/leak.py")
    assert "secret-openai-key" in cats
    assert "secret-github-token" in cats
    assert "secret-aws-access-key" in cats
    assert "secret-private-key" in cats


def test_env_and_secret_paths_detected():
    assert "env-file" in scanner.path_categories(".env")
    assert "env-file" in scanner.path_categories("prod.env")
    assert "env-file" in scanner.path_categories("config/.env.local")
    assert "secret-file" in scanner.path_categories("certs/server.pem")
    assert "secret-file" in scanner.path_categories("keys/id_rsa")
    assert scanner.path_categories("docs/env-notes.md") == set()


def test_model_config_urls_require_test_hosts():
    bad = f"endpoint: {FAKE_PUBLIC_URL}\n"
    assert "config-url" in scanner.scan_text(bad, "config/model.yaml")
    assert scanner.scan_text(f"endpoint: {SAFE_TEST_URL}\n", "config/model.yaml") == set()


def test_base_url_literal_requires_env_or_test_host():
    bad = f"{BASE_URL_KEY} = {FAKE_PUBLIC_URL!r}\n"
    assert scanner.scan_text(bad, "app/client.py") == {"model-url"}

    env_ref = f"{BASE_URL_KEY} = os.getenv({BASE_URL_KEY!r})\n"
    assert scanner.scan_text(env_ref, "app/client.py") == set()

    test_ref = f"{BASE_URL_KEY} = {SAFE_TEST_URL!r}\n"
    assert scanner.scan_text(test_ref, "app/client.py") == set()

    dataclass_field = "    base_url: str | None\n"
    assert scanner.scan_text(dataclass_field, "app/config.py") == set()


def test_vision_env_assignments():
    assert scanner.scan_text(
        f"{ENV_VISION_BASE_URL} = {FAKE_PUBLIC_URL!r}\n", "app/services/vision.py"
    ) == {"model-url"}
    config_cats = scanner.scan_text(
        f"{ENV_VISION_BASE_URL} = {FAKE_PUBLIC_URL!r}\n", "app/config.py"
    )
    assert "model-url" in config_cats
    assert scanner.scan_text(
        f"{ENV_VISION_BASE_URL} = os.getenv({ENV_VISION_BASE_URL!r})\n", "app/config.py"
    ) == set()
    assert scanner.scan_text(
        f"{ENV_VISION_BASE_URL} = {SAFE_TEST_URL!r}\n", "app/config.py"
    ) == set()

    literal_model = scanner.scan_text(f"{VISION_MODEL_VAR} = {FAKE_MODEL_LABEL!r}\n", "app/config.py")
    assert "model-name-literal" in literal_model
    assert scanner.scan_text(
        f"{VISION_MODEL_VAR} = os.getenv({VISION_MODEL_VAR!r})\n", "app/config.py"
    ) == set()
    assert scanner.scan_text(f"{VISION_MODEL_VAR} = 'test-model'\n", "app/config.py") == set()

    literal_key = scanner.scan_text(f"{ENV_VISION_API_KEY} = 'abcdef1234567890'\n", "app/config.py")
    assert "model-secret-literal" in literal_key


def test_model_name_and_versioned_identifiers():
    yaml_text = f"model: {FAKE_MODEL_LABEL}\n"
    assert "model-name-literal" in scanner.scan_text(yaml_text, "config/tournament.yaml")
    assert scanner.scan_text(
        f"model: ${{{VISION_MODEL_VAR}}}\n", "config/tournament.yaml"
    ) == set()
    assert scanner.scan_text(f"use {FAKE_VERSIONED_LABEL}\n", "app/services/vision.py") == {
        "model-version-id"
    }


def test_internal_and_credential_urls():
    private = "link: " + "http" + "://" + "10.0.0.5:8080" + "/x\n"
    assert scanner.scan_text(private, "docs/notes.md") == {"internal-url"}
    single_label = "link: " + "http" + "://" + "router" + ":3456\n"
    assert scanner.scan_text(single_label, "docs/notes.md") == {"internal-url"}
    ip_literal = "link: " + "http" + "://" + "8.8.8.8" + "/x\n"
    assert scanner.scan_text(ip_literal, "docs/notes.md") == {"ip-url"}

    cred_url = (
        "postgres"
        + "://"
        + "admin"
        + ":"
        + "s3cr3tPass123"
        + "@"
        + "db.example.invalid"
        + "/app"
    )
    assert "secret-url-credentials" in scanner.scan_text(cred_url, "docs/notes.md")
    safe_cred_url = (
        "postgres" + "://" + "user" + ":" + "pass" + "@" + "localhost" + "/test"
    )
    assert scanner.scan_text(safe_cred_url, "docs/notes.md") == set()


def test_docs_public_urls_pass():
    doc = "\n".join(
        [
            "public links:",
            "https://" + "www.opendota.com/matches",
            "https://" + "store.steampowered.com/",
            "https://" + "vercel.com/docs",
            "https://" + "example.com/page",
            SAFE_TEST_URL,
            f"model config uses {ENV_VISION_BASE_URL} and {VISION_MODEL_VAR}",
            "https://" + "www.opendota.com/players/1",
        ]
    )
    assert scanner.scan_text(doc, "docs/notes.md") == set()


# ---------------------------------------------------------------------------
# Git snapshot / range / message / pre-push integration tests
# ---------------------------------------------------------------------------


def test_staged_clean_repo_passes(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(
        repo,
        "docs/notes.md",
        "public links: " + "https://" + "www.opendota.com" + " and " + SAFE_TEST_URL + "\n",
    )
    _write(repo, "config/tournament.yaml", f"endpoint: {SAFE_TEST_URL}\n")
    _git(repo, "add", "-A")
    proc = _run_scanner(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == ""


def test_staged_secrets_blocked_and_not_echoed(tmp_path: Path):
    repo = _init_repo(tmp_path)
    leak = "\n".join([f"KEY = {FAKE_SK!r}", f"GH = {FAKE_GH!r}", f"AWS = {FAKE_AWS!r}", FAKE_PEM])
    _write(repo, "app/leak.py", leak + "\n")
    _git(repo, "add", "-A")
    proc = _run_scanner(repo)
    assert proc.returncode == 1
    lines = proc.stdout.strip().splitlines()
    assert lines, "findings expected"
    assert all(re.match(r"^[0-9a-f]{40,64} [a-z0-9-]+$", line) for line in lines)
    categories = {line.split()[1] for line in lines}
    assert {
        "secret-openai-key",
        "secret-github-token",
        "secret-aws-access-key",
        "secret-private-key",
    } <= categories
    _assert_not_leaked(proc, FAKE_SK, FAKE_GH, FAKE_AWS, FAKE_PEM_BODY)


def test_staged_env_and_secret_files_blocked(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(repo, ".env", "FOO=bar\n")
    _write(repo, "certs/server.pem", "dummy content\n")
    _git(repo, "add", "-A")
    proc = _run_scanner(repo)
    assert proc.returncode == 1
    categories = {line.split()[1] for line in proc.stdout.strip().splitlines()}
    assert "env-file" in categories
    assert "secret-file" in categories
    _assert_not_leaked(proc, "FOO=bar")


def test_staged_model_config_url_blocked(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(repo, "config/model.yaml", f"endpoint: {FAKE_PUBLIC_URL}\n")
    _git(repo, "add", "-A")
    proc = _run_scanner(repo)
    assert proc.returncode == 1
    assert "config-url" in proc.stdout
    _assert_not_leaked(proc, FAKE_PUBLIC_URL)


def test_message_mode(tmp_path: Path):
    repo = _init_repo(tmp_path)
    bad_msg = tmp_path / "COMMIT_EDITMSG"
    bad_msg.write_text(f"feat: add key {FAKE_SK}\n", encoding="utf-8")
    proc = _run_scanner(repo, "--message", str(bad_msg))
    assert proc.returncode == 1
    assert "secret-openai-key" in proc.stdout
    _assert_not_leaked(proc, FAKE_SK)

    safe_msg = tmp_path / "SAFE_MSG"
    safe_msg.write_text("feat: add health endpoint\n", encoding="utf-8")
    proc_safe = _run_scanner(repo, "--message", str(safe_msg))
    assert proc_safe.returncode == 0, proc_safe.stdout + proc_safe.stderr

    private_msg = tmp_path / "PRIVATE_MSG"
    private_msg.write_text("see " + "http" + "://" + "10.0.0.5" + "/x\n", encoding="utf-8")
    proc_private = _run_scanner(repo, "--message", str(private_msg))
    assert proc_private.returncode == 1
    assert "internal-url" in proc_private.stdout


def test_range_scans_history_including_removed_secret(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(repo, "README.md", "start\n")
    base = _commit(repo, "initial")
    _write(repo, "app/leak.py", f"KEY = {FAKE_SK!r}\n")
    _commit(repo, "add leak")
    _write(repo, "app/leak.py", "KEY = 'clean'\n")
    head = _commit(repo, "remove leak")

    proc = _run_scanner(repo, "--range", base, head)
    assert proc.returncode == 1
    assert "secret-openai-key" in proc.stdout
    _assert_not_leaked(proc, FAKE_SK)

    # A range that excludes the leaked commit is clean.
    proc_clean = _run_scanner(repo, "--range", head, head)
    assert proc_clean.returncode == 0, proc_clean.stdout + proc_clean.stderr


def test_range_scans_commit_messages(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(repo, "README.md", "start\n")
    base = _commit(repo, "initial")
    _write(repo, "README.md", "changed\n")
    head = _commit(repo, f"note with {FAKE_GH}")

    proc = _run_scanner(repo, "--range", base, head)
    assert proc.returncode == 1
    assert "secret-github-token" in proc.stdout
    _assert_not_leaked(proc, FAKE_GH)


def test_pre_push_scans_pushed_ranges(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write(repo, "README.md", "start\n")
    base = _commit(repo, "initial")
    _write(repo, "app/leak.py", f"KEY = {FAKE_SK!r}\n")
    head = _commit(repo, "add leak")

    row = f"refs/heads/main {head} refs/heads/main {base}\n"
    proc = _run_scanner(repo, "--pre-push", input_text=row)
    assert proc.returncode == 1
    assert "secret-openai-key" in proc.stdout
    _assert_not_leaked(proc, FAKE_SK)

    # Branch deletion rows (zero local SHA) are skipped.
    delete_row = f"(delete) {'0' * 40} refs/heads/old {'0' * 40}\n"
    proc_delete = _run_scanner(repo, "--pre-push", input_text=delete_row)
    assert proc_delete.returncode == 0, proc_delete.stdout + proc_delete.stderr

    # New branch push (zero remote SHA) scans commits not reachable from remotes.
    new_row = f"refs/heads/feat {head} refs/heads/feat {'0' * 40}\n"
    proc_new = _run_scanner(repo, "--pre-push", input_text=new_row)
    assert proc_new.returncode == 1
    assert "secret-openai-key" in proc_new.stdout
    _assert_not_leaked(proc_new, FAKE_SK)
