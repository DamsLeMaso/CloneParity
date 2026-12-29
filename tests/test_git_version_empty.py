from unittest.mock import patch

from cloneparity.gitutil import git_version


def test_empty_git_version_is_unknown():
    with patch("cloneparity.gitutil.git", return_value=" \n"):
        assert git_version() == "unknown"


def test_nonempty_git_version_is_preserved():
    with patch("cloneparity.gitutil.git", return_value="git version 2.45.0\n"):
        assert git_version() == "git version 2.45.0"
