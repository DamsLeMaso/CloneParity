# Tests pass locally but fail in CI: find the file you never committed

A test suite that passes on your machine and fails in CI, or in a fresh
clone, usually reads something that only exists in your working tree: a
git-ignored config file, a fixture caught by a broad ignore pattern, a
generated module, an environment variable. The CI log tells you *that* a file
is missing, often several layers away from the cause. This guide shows how to
find *which* local items the tests need, and check the answer, in a minute.

## Reproduce it

A small project whose test reads an ignored settings file:

```bash
git init demo && cd demo
mkdir tests config
cat > tests/test_app.py <<'PY'
import json, unittest
from pathlib import Path

class SettingsTest(unittest.TestCase):
    def test_timeout(self):
        settings = json.loads(Path("config/settings.local.json").read_text())
        self.assertEqual(settings["timeout"], 30)
PY
echo '{"timeout": 30}' > config/settings.local.json
printf 'config/*.local.json\n.env\n' > .gitignore
echo "TOKEN=xyz" > .env
git add -A && git commit -m init
python -m unittest discover -s tests     # passes here
```

The tests pass. Push this and CI fails with `FileNotFoundError`.

## Find what the tests depend on

```bash
uvx cloneparity check -- python -m unittest discover -s tests
```

(or `pipx install cloneparity`, then `cloneparity check -- ...`). It runs the
command in fresh checkouts of `HEAD`, restores your local items in
combinations, and keeps the smallest set that makes it pass:

```text
candidates: 2 ignored, 1 untracked; 1 withheld as secret, 0 excluded
...
BROKEN (confirmed): A fresh checkout fails. Restoring 1 local item(s) makes it
pass. Verified: the set passes on its own and every item is necessary.
required:
  ignored config/settings.local.json [fix: copy]
suggested fixes (hints, not verified):
  .worktreeinclude: config/settings.local.json
```

Nine runs of the command, under 10 seconds here. Things to note:

- `.env` was recognised as a secret and never copied into a checkout.
- The answer is checked: the required set alone passes, and removing any item
  from it fails again. Unrelated local files are tested and left out.
- Your working tree is not modified. Everything happens in temporary
  checkouts.

## Fix it

Pick the fix that matches the item:

| Item | Usual fix |
|---|---|
| A fixture or test data file caught by an ignore pattern | Commit it (`git add -f`), or narrow the pattern. |
| A local config file | Commit a default or an example, and have the code fall back to it; in CI, create it from a secret. |
| A generated file (`version.py`, protobuf output) | Generate it in CI before the tests (`--setup "make gen"` lets you check that). |
| An environment variable | Set it in CI; `check --env NAME` confirms it is needed. |

Then check that a fresh clone passes, with the setup command your CI runs:

```bash
cloneparity verify --setup "npm ci" -- npm test
```

`verify` is the quick version: one run in a fresh checkout (two if it fails).
Exit code 0 means a fresh clone passes.

## In CI itself

The same check can run on pull requests, so a test that silently depends on an
uncommitted file is caught before it reaches `main`. See the
[GitHub Action](../GITHUB_ACTION.md).

## Related

- [A new git worktree is missing .env and local config](worktree-missing-files.md)
- [CLI reference](../CLI.md)
