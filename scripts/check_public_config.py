#!/usr/bin/env python3
"""Public-repository configuration scanner (Python stdlib + git only).

Scans git objects/snapshots for obvious credentials, secret files, and
non-public or literal model-configuration URLs/identifiers.

Modes:
  (default)            scan the staged snapshot (``git write-tree`` + ``ls-tree``)
  --range BASE HEAD    scan commits in ``BASE..HEAD`` (empty/zero BASE = all history)
                       and the blobs introduced in that range
  --message FILE       scan a commit message file (``-`` reads stdin)
  --pre-push           read pre-push stdin rows and scan each pushed range

Findings are written to stdout as ``<object-id> <reason-category>``.  The
matched content is never printed.  Exit status: 0 clean, 1 findings, 2 usage/git
error.
"""

from __future__ import annotations

import argparse
import ipaddress
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ZERO_SHA_RE = re.compile(r"^0+$")

# ---------------------------------------------------------------------------
# Content rules
# ---------------------------------------------------------------------------

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("secret-openai-key", re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")),
    (
        "secret-github-token",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"
            r"|\bgithub_pat_[A-Za-z0-9_]{16,}\b"
        ),
    ),
    ("secret-aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "secret-private-key",
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"),
    ),
    ("secret-slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("secret-google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("secret-stripe-key", re.compile(r"\b[rs]k_(?:live|test)_[0-9A-Za-z]{16,}\b")),
    (
        "secret-jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
)

# Generic quoted credential assignment (env-style keys / config dicts).
GENERIC_ASSIGN_RE = re.compile(
    r"""(?m)^\s*(?:export\s+)?["']?(?P<key>[A-Za-z][A-Za-z0-9_]*)["']?\s*[:=]\s*["'](?P<val>[^"'\n]{12,})["']"""
)
SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|_)(?:api_?key|apikey|secret|secret_key|token|password|passwd|access_key|private_key)$"
)

URL_CRED_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://(?P<user>[^/\s:@]{1,64}):(?P<pass>[^/\s@]{1,128})@"
)
CRED_PLACEHOLDERS = {
    "user",
    "username",
    "pass",
    "password",
    "pwd",
    "test",
    "demo",
    "example",
    "fake",
    "dummy",
    "mock",
    "root",
    "admin",
    "postgres",
    "guest",
    "changeme",
    "change-me",
}
CRED_PLACEHOLDER_RE = re.compile(
    r"(?i)(?:test|fake|dummy|mock|example|sample|placeholder|changeme|change-me|your[_-])"
)

ENV_REF_RE = re.compile(
    r"(?:os\.environ|os\.getenv|\bgetenv\s*\(|\b\w*env\w*\s*\("
    r"|process\.env|import\.meta\.env|\benv::var!?\s*\(|ENV\["
    r"|\$\{[A-Za-z_]\w*\}|\$[A-Za-z_]\w*)"
)

PLACEHOLDER_RE = re.compile(
    r"(?i)\b(?:test|testing|fake|dummy|mock|sample|example|stub|placeholder|"
    r"changeme|change[_ -]?me|todo|none|null|empty|foo|bar)\w*"
    r"|your[_-]|<[^>]+>|\{[^{}]*\}|xxx+"
)
ANNOTATION_START_RE = re.compile(
    r"^(?:str|int|float|bool|bytes|None|Any|Optional|Union|List|Dict|Path|"
    r"Sequence|Mapping|Iterable|Literal|Callable|object)\b"
)

# Paths / names.
ENV_FILE_RE = re.compile(r"^(?:\.env.*|.*\.env|.*\.env\..*)$")
SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".p8")
SECRET_FILE_NAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}

# URLs and hosts.
URL_RE = re.compile(r"\b(?:https?|wss?)://[^\s<>'\"`()]+", re.I)
TEST_HOST_EXACT = {
    "localhost",
    "127.0.0.1",
    "::1",
    "0.0.0.0",
    "example.com",
    "example.org",
    "example.net",
    "example",
    "test",
    "invalid",
}
TEST_HOST_SUFFIXES = (
    ".invalid",
    ".test",
    ".example",
    ".localhost",
    ".example.com",
    ".example.org",
    ".example.net",
)
INTERNAL_TLDS = (
    ".internal",
    ".local",
    ".localdomain",
    ".lan",
    ".corp",
    ".intranet",
    ".home.arpa",
    ".private",
)

MODEL_FILE_TOKEN_RE = re.compile(
    r"(?i)(?:FISH_|VISION_|base[-_]?url|api[-_]?base|api[-_]?url"
    r"|model[-_]?(?:url|endpoint|name)|chat/completions)"
)
MODEL_LINE_TOKEN_RE = MODEL_FILE_TOKEN_RE

ENV_ASSIGN_RE = re.compile(
    r"""(?m)(?:^|[\s{,\[(])["']?(?P<name>(?:FISH|VISION)_[A-Z0-9_]+)["']?\s*[:=]\s*(?P<value>[^,}\n]+)"""
)
BASE_URL_ASSIGN_RE = re.compile(
    r"""(?i)\bbase[-_]?url\b["']?\s*(?:=|:)\s*(?P<value>[^\n]+)"""
)
MODEL_ASSIGN_RE = re.compile(
    r"""(?i)\b[A-Za-z0-9_]*model(?:_name)?\b\s*(?:=|:)\s*["'](?P<value>[^"'\n]+)["']"""
)
YAML_MODEL_RE = re.compile(
    r"""(?m)^\s*(?:-\s*)?["']?[A-Za-z0-9_]*model(?:_name)?["']?\s*:\s*(?P<value>[^\s#;][^#\n]*?)\s*$"""
)
MODEL_VERSION_ID_RE = re.compile(
    r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*-(?:v\d+(?:\.\d+)*|20[2-3]\d\d{4}|20[2-3]\d-\d{2}-\d{2})\b"
)

CONFIG_SUFFIXES = (".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_doc_path(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    return p.startswith("docs/") or p.endswith((".md", ".rst", ".txt"))


def _is_config_path(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    name = posixpath.basename(p)
    if _is_doc_path(p):
        return False
    if p.startswith("config/") or p == "vercel.json":
        return True
    if p in {"app/config.py", "app/settings.py"}:
        return True
    if p.startswith(("tests/", "sim/")):
        return False
    if name.startswith("."):
        return False
    return p.endswith(CONFIG_SUFFIXES)


def path_categories(path: str) -> set[str]:
    p = path.replace("\\", "/")
    name = posixpath.basename(p)
    lower = name.lower()
    found: set[str] = set()
    if ENV_FILE_RE.match(name):
        found.add("env-file")
    if lower.endswith(SECRET_FILE_SUFFIXES) or lower in SECRET_FILE_NAMES:
        found.add("secret-file")
    return found


def is_test_host(host: str) -> bool:
    host = host.lower().strip("[]")
    if not host:
        return False
    if host in TEST_HOST_EXACT:
        return True
    return host.endswith(TEST_HOST_SUFFIXES)


def classify_host(host: str) -> str | None:
    """Return a finding category for a non-test host, or None if fine."""
    host = host.lower().strip("[]")
    if not host or is_test_host(host):
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback or ip.is_unspecified:
            return None
        if ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return "internal-url"
        return "ip-url"
    if host.endswith(INTERNAL_TLDS):
        return "internal-url"
    if "." not in host:
        return "internal-url"
    return None


def _iter_urls(text: str) -> list[str]:
    urls: list[str] = []
    for match in URL_RE.finditer(text):
        raw = match.group(0).rstrip(".,;:!?")
        if "://" in raw and raw.split("://", 1)[1]:
            urls.append(raw)
    return urls


def _url_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _unquote(value: str) -> str:
    v = value.strip()
    quoted = re.match(r"""^(["'])(.*?)\1""", v)
    if quoted:
        return quoted.group(2).strip()
    v = re.sub(r"\s+#.*$", "", v).strip()
    return v.rstrip(",;").strip()


def _is_env_ref(value: str) -> bool:
    return bool(ENV_REF_RE.search(value))


def _is_dynamic(value: str) -> bool:
    return ("{" in value and "}" in value) or "%s" in value


def _is_placeholder(value: str) -> bool:
    v = _unquote(value)
    if not v:
        return True
    return bool(PLACEHOLDER_RE.search(v))


def _is_relative(value: str) -> bool:
    v = _unquote(value)
    return v.startswith(("/", "./", "../"))


def _is_identifier_ref(value: str) -> bool:
    """Unquoted identifier / attribute reference, not a literal."""
    return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$", value.strip()))


def _is_model_context_path(path: str) -> bool:
    p = path.replace("\\", "/").lower()
    if _is_doc_path(p) or p.startswith(("tests/", "sim/")):
        return False
    name = posixpath.basename(p)
    stem, dot, ext = name.rpartition(".")
    if not dot:
        return False
    if ext in {"py", "js", "mjs", "ts"} and any(
        token in stem for token in ("fish", "vision", "model", "llm")
    ):
        return True
    return False


def _is_test_url_value(value: str) -> bool:
    urls = _iter_urls(value)
    if not urls:
        return False
    return all(is_test_host(_url_host(u)) for u in urls)


def _looks_like_test_literal(value: str) -> bool:
    v = value.strip().lower()
    if not v:
        return True
    if any(
        marker in v
        for marker in (
            ".invalid",
            ".test",
            "localhost",
            "127.0.0.1",
            "example.com",
            "example.org",
            "example.net",
        )
    ):
        return True
    if "." not in v and "/" not in v and ":" not in v:
        return bool(PLACEHOLDER_RE.search(v))
    return False


def _check_env_assignment(name: str, raw_value: str) -> set[str]:
    value = raw_value.strip()
    if not value:
        return set()
    upper = name.upper()
    if upper.endswith(("_BASE_URL", "_URL", "_ENDPOINT", "_HOST", "_API_BASE")):
        if _is_env_ref(value):
            return set()
        literal = _unquote(value)
        if not literal or _is_dynamic(literal):
            return set()
        if _iter_urls(literal):
            return set() if _is_test_url_value(literal) else {"model-url"}
        if _is_relative(literal) or _looks_like_test_literal(literal):
            return set()
        return {"model-url"}
    if upper.endswith(("_MODEL", "_MODEL_NAME")):
        if _is_env_ref(value) or _is_placeholder(value) or _is_dynamic(value):
            return set()
        return {"model-name-literal"}
    if upper.endswith(("_API_KEY", "_KEY", "_SECRET", "_TOKEN")):
        if _is_env_ref(value) or _is_placeholder(value) or _is_dynamic(value):
            return set()
        return {"model-secret-literal"}
    return set()


def _check_base_url_value(raw_value: str, allow_dotted_ref: bool = False) -> set[str]:
    value = raw_value.strip()
    if not value:
        return set()
    if _is_env_ref(value):
        return set()
    literal = _unquote(value)
    if not literal or _is_dynamic(literal) or _is_relative(literal):
        return set()
    urls = _iter_urls(literal)
    if urls:
        return set() if _is_test_url_value(literal) else {"model-url"}
    if not value.lstrip().startswith(("'", '"')):
        candidate = literal.rstrip(")")
        if _is_identifier_ref(candidate) and (allow_dotted_ref or "." not in candidate):
            return set()
    if _looks_like_test_literal(literal):
        return set()
    return {"model-url"}


def _check_model_name_value(raw_value: str) -> set[str]:
    value = raw_value.strip()
    if not value:
        return set()
    if _is_env_ref(value) or _is_placeholder(value) or _is_dynamic(value):
        return set()
    return {"model-name-literal"}


def _has_internal_credentials(url_match: re.Match[str]) -> bool:
    user = url_match.group("user").strip()
    password = url_match.group("pass").strip()
    if _is_env_ref(password) or _is_dynamic(password):
        return False
    u_placeholder = user.lower() in CRED_PLACEHOLDERS or bool(CRED_PLACEHOLDER_RE.search(user))
    p_placeholder = password.lower() in CRED_PLACEHOLDERS or bool(CRED_PLACEHOLDER_RE.search(password))
    return not (u_placeholder and p_placeholder)


def scan_text(text: str, path: str = "") -> set[str]:
    """Return the set of finding categories in ``text`` (for ``path``)."""
    categories: set[str] = set()
    doc = _is_doc_path(path)
    config_file = _is_config_path(path)

    # 1. Explicit credential patterns.
    for category, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            categories.add(category)

    # 2. Credentials embedded in URLs.
    for match in URL_CRED_RE.finditer(text):
        if _has_internal_credentials(match):
            categories.add("secret-url-credentials")

    # 3. Generic quoted secret assignment.
    for match in GENERIC_ASSIGN_RE.finditer(text):
        key = match.group("key")
        value = match.group("val")
        if not SENSITIVE_KEY_RE.search(key):
            continue
        if _is_env_ref(value) or _is_placeholder(value) or _is_dynamic(value):
            continue
        categories.add("secret-assignment")

    # 4. Versioned model identifiers (mask URLs first to avoid path false positives).
    masked = URL_RE.sub(lambda m: " " * len(m.group(0)), text)
    if MODEL_VERSION_ID_RE.search(masked):
        categories.add("model-version-id")

    # 5. URL checks (line oriented for model-context detection).
    file_model_context = bool(MODEL_FILE_TOKEN_RE.search(text)) or _is_model_context_path(path)
    for line in text.splitlines():
        urls = _iter_urls(line)
        if not urls:
            continue
        line_model_context = bool(MODEL_LINE_TOKEN_RE.search(line))
        for url in urls:
            host = _url_host(url)
            if not host:
                continue
            if is_test_host(host):
                continue
            if config_file:
                categories.add("config-url")
            elif (not doc and file_model_context) or line_model_context:
                categories.add("model-url")
            else:
                host_category = classify_host(host)
                if host_category:
                    categories.add(host_category)

    # 6. Model configuration env assignments (FISH_* / VISION_*).
    for match in ENV_ASSIGN_RE.finditer(text):
        categories |= _check_env_assignment(match.group("name"), match.group("value"))

    # 7. base_url assignments / annotations.
    allow_dotted_ref = not config_file and not doc and path.lower().endswith(
        (".py", ".js", ".mjs", ".ts")
    )
    for line in text.splitlines():
        for match in BASE_URL_ASSIGN_RE.finditer(line):
            raw_value = match.group("value").strip()
            if ANNOTATION_START_RE.match(_unquote(raw_value)):
                continue
            categories |= _check_base_url_value(raw_value, allow_dotted_ref=allow_dotted_ref)

    # 8. Model-name assignments.
    for match in MODEL_ASSIGN_RE.finditer(text):
        categories |= _check_model_name_value(match.group("value"))
    if config_file:
        for match in YAML_MODEL_RE.finditer(text):
            categories |= _check_model_name_value(match.group("value"))

    return categories


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


class ScannerError(RuntimeError):
    pass


def _git(repo: Path, *args: str, input_bytes: bytes | None = None, check: bool = True) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input_bytes,
        capture_output=True,
    )
    if check and proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ScannerError(detail or f"git {' '.join(args)} failed")
    return proc.stdout


def _git_ok(repo: Path, *args: str) -> bool:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    return proc.returncode == 0


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _scan_bytes(content: bytes, path: str) -> set[str]:
    categories = path_categories(path)
    if b"\x00" in content:
        return categories
    categories |= scan_text(_decode(content), path)
    return categories


def _scan_blob(repo: Path, oid: str, path: str, cache: dict[str, bytes]) -> set[str]:
    if oid not in cache:
        cache[oid] = _git(repo, "cat-file", "blob", oid)
    return _scan_bytes(cache[oid], path)


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------


def scan_staged(repo: Path) -> set[tuple[str, str]]:
    """Scan the index snapshot (``git write-tree`` + ``ls-tree``)."""
    tree = _decode(_git(repo, "write-tree")).strip()
    if not tree:
        return set()
    raw = _git(repo, "ls-tree", "-r", "-z", "--full-tree", tree)
    findings: set[tuple[str, str]] = set()
    cache: dict[str, bytes] = {}
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        meta, sep, path_bytes = entry.partition(b"\t")
        if not sep:
            continue
        parts = meta.decode("utf-8", errors="replace").split()
        if len(parts) < 3:
            continue
        obj_type, oid = parts[1], parts[2]
        if obj_type != "blob":
            continue
        path = _decode(path_bytes)
        for category in _scan_blob(repo, oid, path, cache):
            findings.add((oid, category))
    return findings


def _resolve_commit(repo: Path, ref: str) -> str:
    return _decode(_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")).strip()


def _batch_object_types(repo: Path, oids: list[str]) -> dict[str, str]:
    if not oids:
        return {}
    payload = ("\n".join(oids) + "\n").encode("ascii")
    out = _decode(
        _git(
            repo,
            "cat-file",
            "--batch-check=%(objectname) %(objecttype)",
            input_bytes=payload,
        )
    )
    result: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            result[parts[0]] = parts[1]
    return result


def _scan_commit_range(
    repo: Path,
    rev_args: list[str],
) -> set[tuple[str, str]]:
    """Scan commit messages and new blobs for ``rev_args`` (as passed to rev-list)."""
    findings: set[tuple[str, str]] = set()

    commits = [line.strip() for line in _decode(_git(repo, "rev-list", *rev_args)).splitlines() if line.strip()]
    for sha in commits:
        message = _decode(_git(repo, "log", "-1", "--format=%B", sha))
        for category in scan_text(message, "commit-message"):
            findings.add((sha, category))

    objects = _decode(_git(repo, "rev-list", "--objects", *rev_args)).splitlines()
    oid_to_path: dict[str, str] = {}
    for line in objects:
        parts = line.split(" ", 1)
        if not parts:
            continue
        oid = parts[0].strip()
        if not oid:
            continue
        if len(parts) == 2 and oid not in oid_to_path:
            oid_to_path[oid] = parts[1].strip()
    if not oid_to_path:
        return findings

    unique_oids = list(oid_to_path)
    types = _batch_object_types(repo, unique_oids)
    blob_oids = [oid for oid in unique_oids if types.get(oid) == "blob"]
    cache: dict[str, bytes] = {}
    for oid in blob_oids:
        path = oid_to_path.get(oid, "")
        for category in _scan_blob(repo, oid, path, cache):
            findings.add((oid, category))
    return findings


def scan_range(repo: Path, base: str, head: str) -> set[tuple[str, str]]:
    head_sha = _resolve_commit(repo, head)
    if base and not ZERO_SHA_RE.match(base):
        base_sha = _resolve_commit(repo, base)
        rev_args = [f"{base_sha}..{head_sha}"]
    else:
        rev_args = [head_sha]
    return _scan_commit_range(repo, rev_args)


def scan_pre_push(repo: Path, rows: str) -> set[tuple[str, str]]:
    findings: set[tuple[str, str]] = set()
    for row in rows.splitlines():
        parts = row.split()
        if len(parts) != 4:
            continue
        _local_ref, local_sha, _remote_ref, remote_sha = parts
        if ZERO_SHA_RE.match(local_sha):
            continue
        if not _git_ok(repo, "cat-file", "-e", f"{local_sha}^{{commit}}"):
            continue
        if not ZERO_SHA_RE.match(remote_sha) and _git_ok(
            repo, "cat-file", "-e", f"{remote_sha}^{{commit}}"
        ):
            rev_args = [f"{remote_sha}..{local_sha}"]
        else:
            rev_args = [local_sha, "--not", "--remotes"]
        findings |= _scan_commit_range(repo, rev_args)
    return findings


def scan_message_file(repo: Path, message_path: str) -> set[tuple[str, str]]:
    if message_path == "-":
        content = sys.stdin.buffer.read()
    else:
        path = Path(message_path)
        if not path.is_absolute() and not path.exists():
            candidate = repo / path
            if candidate.exists():
                path = candidate
        content = path.read_bytes()
    if b"\x00" in content:
        return set()
    findings: set[tuple[str, str]] = set()
    for category in scan_text(_decode(content), "commit-message"):
        findings.add(("commit-msg", category))
    return findings


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_findings(findings: set[tuple[str, str]]) -> None:
    for identifier, category in sorted(findings):
        print(f"{identifier} {category}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan the public repo snapshot/history for leaked configuration."
    )
    parser.add_argument("--repo", default=".", help="path to the git repository")
    parser.add_argument(
        "--range",
        nargs=2,
        metavar=("BASE", "HEAD"),
        help="scan BASE..HEAD commit range (empty/zero BASE scans all history)",
    )
    parser.add_argument("--message", metavar="FILE", help="scan a commit message file")
    parser.add_argument(
        "--pre-push",
        action="store_true",
        help="scan pushed ranges from pre-push stdin rows",
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    try:
        if args.message is not None:
            findings = scan_message_file(repo, args.message)
        elif args.range is not None:
            findings = scan_range(repo, args.range[0], args.range[1])
        elif args.pre_push:
            findings = scan_pre_push(repo, sys.stdin.read())
        else:
            findings = scan_staged(repo)
    except (ScannerError, OSError) as exc:
        print(f"check_public_config: {exc}", file=sys.stderr)
        return 2

    if findings:
        _print_findings(findings)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
