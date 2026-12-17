"""Reviewed, language-neutral impact policy. Pure planning; never executes commands."""
from __future__ import annotations

import hashlib
import json
import re
from collections import deque

SCHEMA = 1
MAX_POLICY_BYTES = 256 * 1024
MAX_COMPONENTS = 128
MAX_PATTERNS = 2048
# Conservative defaults. Policy authors can protect additional custom harnesses.
PROTECTED_NAMES = {
    "conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "cargo.toml", "cargo.lock", "global.json", "directory.build.props",
    "directory.build.targets", "makefile", "cmakelists.txt", ".gitignore",
    ".gitattributes", ".gitmodules", "cloneparity.json", "agents.md", "claude.md",
    "jest.config.js", "jest.config.ts", "vitest.config.js", "vitest.config.ts",
    "playwright.config.ts", "pom.xml", "build.gradle", "build.gradle.kts",
}
PROTECTED_DIRS = {"test", "tests", "__tests__", "spec", "specs", ".github", ".claude", ".codex"}
GLOBAL_NAMES = PROTECTED_NAMES | {"uv.lock", "requirements.txt", "requirements-dev.txt",
                                "tsconfig.json", "dockerfile", "docker-compose.yml"}


class PolicyError(ValueError):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PolicyError("duplicate JSON key: " + key)
        result[key] = value
    return result


def _keys(data, required, optional=()):
    if not isinstance(data, dict) or not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise PolicyError("invalid policy fields")


def _argv(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= 128
            or not all(isinstance(s, str) and len(s) <= 8192 and "\0" not in s for s in value)
            or not value[0].strip()):
        raise PolicyError("command must be a nonempty argument array")
    return value


def _patterns(values, allow_empty=True):
    if not isinstance(values, list) or (not allow_empty and not values):
        raise PolicyError("paths must be an array of literal files or directory prefixes")
    result = []
    for value in values:
        if not isinstance(value, str) or not value or len(value) > 1024:
            raise PolicyError("invalid path prefix")
        parts = value.rstrip("/").split("/")
        if (any(not p or p in {".", ".."} or p.casefold() == ".git"
                or any(c in p for c in '\\:*?"<>|[]') or any(ord(c) < 32 or ord(c) == 127 for c in p)
                for p in parts) or value.endswith("//")):
            raise PolicyError("unsafe path prefix: use relative literal paths, directory prefixes ending in /")
        result.append(value)
    if len(set(result)) != len(result):
        raise PolicyError("duplicate path prefix")
    return result


def parse_policy(raw):
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyError("policy exceeds 256 KiB")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise PolicyError("invalid policy JSON") from exc
    _keys(data, ("schema", "base", "full", "components"), ("protected", "global_inputs", "setup", "executor"))
    if type(data["schema"]) is not int or data["schema"] != SCHEMA:
        raise PolicyError("unsupported policy schema")
    base = data["base"]
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise PolicyError("base must be the independently reviewed full Git object ID")
    full = _argv(data["full"])
    setup = data.get("setup")
    if setup is not None and (not isinstance(setup, str) or not setup.strip() or "\0" in setup):
        raise PolicyError("setup must be a trusted shell string or null")
    protected = _patterns(data.get("protected", []))
    global_inputs = _patterns(data.get("global_inputs", []))
    components = data["components"]
    if not isinstance(components, dict) or len(components) > MAX_COMPONENTS:
        raise PolicyError("components must be an object with at most 128 entries")
    normalized = {}
    for name, item in components.items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name):
            raise PolicyError("invalid component ID")
        _keys(item, ("paths", "command"), ("depends_on",))
        dependencies = item.get("depends_on", [])
        if (not isinstance(dependencies, list) or not all(isinstance(d, str) and d in components
                for d in dependencies) or len(set(dependencies)) != len(dependencies)):
            raise PolicyError("unknown or duplicate component dependency")
        normalized[name] = {"paths": _patterns(item["paths"], False), "depends_on": dependencies,
                            "command": _argv(item["command"])}
    if len(protected) + len(global_inputs) + sum(len(c["paths"]) for c in normalized.values()) > MAX_PATTERNS:
        raise PolicyError("policy exceeds path-prefix budget")
    result = {"schema": SCHEMA, "base": base, "full": full, "setup": setup, "protected": protected,
              "global_inputs": global_inputs, "components": normalized}
    if "executor" in data:
        if setup is not None:
            raise PolicyError("executor policies prohibit host setup; prepare dependencies in the image")
        from .oci_executor import validate_executor
        try:
            result["executor"] = validate_executor(data["executor"])
        except ValueError as exc:
            raise PolicyError(str(exc)) from exc
    return result


def matches(path, patterns):
    # Casefold conservatively even on case-sensitive hosts.
    path = path.casefold()
    return any(path.startswith(p.casefold()) if p.endswith("/") else path == p.casefold()
               for p in patterns)


def protection(path, policy):
    parts = path.casefold().split("/")
    name = parts[-1]
    if (matches(path, policy["protected"]) or any(p in PROTECTED_DIRS for p in parts[:-1])
            or name in PROTECTED_NAMES or name.startswith("test_") or name.endswith(("_test.py", "_test.go"))
            or re.search(r"\.(?:test|spec)\.[^.]+$", name)):
        return True
    return False


def plan(policy, changes):
    """Compute reverse-transitive impact. Unknown/deleted/global inputs force full scope.

    changes: iterable of (path, kind), from the exact working snapshot.
    A declared graph is not proof of completeness.
    """
    components = policy["components"]
    direct = set()
    protected, unknown, global_changes, deleted = [], [], [], []
    for path, kind in sorted(changes):
        if protection(path, policy):
            protected.append(path)
        if (matches(path, policy["global_inputs"]) or path.casefold().split("/")[-1] in GLOBAL_NAMES
                or path.casefold().endswith((".csproj", ".fsproj", ".vbproj", ".sln", ".slnx", ".props", ".targets"))):
            global_changes.append(path)
        if kind == "deleted":
            deleted.append(path)
        owners = {name for name, c in components.items() if matches(path, c["paths"])}
        if not owners:
            unknown.append(path)
        direct.update(owners)
    reverse = {name: set() for name in components}
    for name, c in components.items():
        for dep in c["depends_on"]:
            reverse[dep].add(name)
    impacted = set(direct)
    queue = deque(sorted(direct))
    while queue:
        for dependent in sorted(reverse[queue.popleft()]):
            if dependent not in impacted:
                impacted.add(dependent)
                queue.append(dependent)
    reasons = []
    for label, paths in (("protected_changes", protected), ("unknown_paths", unknown),
                         ("global_inputs", global_changes), ("deleted_paths", deleted)):
        if paths:
            reasons.append(label)
    if not impacted:
        reasons.append("no_affected_components")
    if impacted and impacted == set(components):
        reasons.append("all_components_affected")
    full = bool(reasons)
    # Deduplicate identical tasks without reordering their arguments.
    commands = []
    for name in sorted(impacted):
        cmd = components[name]["command"]
        if cmd not in commands:
            commands.append(cmd)
    return {"direct": sorted(direct), "affected": sorted(impacted), "protected": protected,
            "unknown": unknown, "global": global_changes, "deleted": deleted,
            "fallback_reasons": reasons, "scope": "full" if full else "affected",
            "commands": [policy["full"]] if full else commands}
