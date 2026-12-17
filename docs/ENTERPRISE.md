# Enterprise pilot: committed-change gate

An agent's local report is not an independent authorization to merge.
Run this pilot from a separate, trusted CI workflow with a pinned
CloneParity distribution, an independently managed policy, and a disposable
runner. Never load the policy or gate implementation from the untrusted
candidate. Do not expose secrets, signing keys or write credentials to
candidate code. Never use a privileged pull_request_target job to execute
untrusted pull request code.

## Exact commit verification

1. The CI controller selects the exact candidate (including a merge-queue
   commit if applicable) and its approved ancestor. Fetch sufficient history.
2. The controller supplies an external policy as in ASSURANCE.md, with
   base set to the approved ancestor, reviewed full command and custom
   protected harness paths. Pin its SHA-256 independently.
3. Check out the exact candidate in a clean repository and execute:

       cloneparity commit-gate --repo /runner/candidate --candidate FULL_COMMIT_ID --policy /trusted/policy.json --expect-policy SHA256 --report /runner/evidence.json

This compares the committed base-to-candidate delta with renames disabled,
so deleting or renaming a protected file is still visible. It rejects
divergent/missing ancestry, changed symlinks/submodules, replacement refs,
grafts, dirty snapshots and stale pins. It always executes fresh full
tests, never affected-only tests or a cached verdict. A preview exits 2.
A zero exit requires fresh successful command runs, unchanged captured
source, unchanged policy and successful temporary cleanup. The report
contains exact commit and policy identities and compact result counts.
Build/dependency inputs and policy global inputs also require independent
review, not just files explicitly marked protected. Legitimate protected
edits need a newly approved base/policy; the gate does not approve changes
itself. Git delta output is bounded; local Git preparation is not a hard
deadline and should be covered by the CI runner timeout.

## Trust boundary

This is an experimental gate, not a sandbox or attestation signer. The
runner and Git configuration must be independently controlled, and
candidate commands must be contained by the organization's isolation
mechanism. The existing base environment includes HOME and PATH; filtering
variables alone does not isolate a host. Do not put key material in the
runner. Use a required status check whose source is controlled by the
organization, and verify the check refers to the actual merge candidate.

References: [GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets),
[in-toto test-result predicate](https://github.com/in-toto/attestation/blob/main/spec/predicates/test-result.md),
[SLSA provenance requirements](https://slsa.dev/spec/v1.2/build-requirements).
Future work: independent verifier service and authenticated standard
attestations, immutable executor inputs, branch/merge-queue integration,
public benchmark corpus with measured missed failures and cost, operational
documentation and versioned report schemas. No SLSA certification or
enterprise adoption is claimed.
