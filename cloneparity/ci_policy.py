"""Bind a centrally reviewed OCI policy template to a controller-selected Git base."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from .attestation import canonical, decode, read
from .policy import MAX_POLICY_BYTES, parse_policy


def bind(raw, expected_sha, base):
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError("unapproved template bytes")
    if len(raw) > MAX_POLICY_BYTES:
        raise ValueError("template exceeds policy limit")
    template = decode(raw)
    if not isinstance(template, dict) or "base" in template:
        raise ValueError("template must be an object without a base field")
    policy = parse_policy(canonical(dict(template, base=base)))
    if "executor" not in policy:
        raise ValueError("central CI templates require an OCI executor")
    payload = canonical(policy) + b"\n"
    parse_policy(payload)
    return payload


def outside(root, path):
    path = Path(path).absolute()
    if path.is_symlink() or path.resolve().is_relative_to(root):
        raise ValueError("template and output must be outside the candidate checkout")
    return path


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("repo", "template", "expect-template", "base", "output"):
        p.add_argument("--" + key, required=True)
    args = p.parse_args(argv)
    try:
        root = Path(args.repo).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("candidate directory unavailable")
        template = outside(root, args.template)
        output = outside(root, args.output)
        payload = bind(read(template, MAX_POLICY_BYTES), args.expect_template, args.base)
        # Never overwrite an existing policy. The controller owns this directory.
        with output.open("xb") as stream:
            stream.write(payload)
        print(json.dumps({"policy_sha256": hashlib.sha256(payload).hexdigest(),
                          "template_sha256": args.expect_template, "base": args.base}))
        return 0
    except (OSError, ValueError, TypeError, RecursionError):
        print("CI policy refused: invalid, unavailable or unapproved input.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
