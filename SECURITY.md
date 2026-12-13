# Security policy

## Supported versions

Security fixes go into the latest release only.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: on the repository's
**Security** tab, choose **Report a vulnerability**. If that option is not
available, open an issue that asks for a private contact and contains no
details. You should get a first answer within a week.

Useful details: CloneParity version, operating system, Git and Python
versions, and the smallest repository layout and command that show the
problem. Do not include real secrets; use fake values.

## Scope

In scope, for example:

- CloneParity writing to, deleting from, or running a command in the analyzed
  repository, outside of `--baseline-in-place`;
- writing through a symbolic link or junction, or outside the work directory;
- a secret file's content being copied into a checkout although secret
  protection is on, or a secret value appearing in a report or log;
- report injection, for example HTML in a file name executing in the HTML report;
- the MCP server or GitHub Action running something other than what it was asked to run.

Out of scope: what the command under analysis does. CloneParity runs it as
you, with your network access and your home directory; it is not a sandbox
(see the README's *Safety* section). Secret detection is heuristic: a secret
with no recognizable name or format is not detected, and reports of such
cases are improvements rather than vulnerabilities.
