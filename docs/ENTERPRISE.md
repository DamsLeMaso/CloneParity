# Enterprise pilot: committed-change gate

For centrally reviewed templates and CI deployment examples, see
[Enterprise CI integration](ENTERPRISE-CI.md).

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
itself. Git delta output is bounded at 8 MiB, and each delta Git subprocess
has a 30-second read/wait deadline. Timeout and oversize output are
inconclusive. Other Git preparation and OS-level cleanup still require
an outer CI runner timeout. Diff settings cannot suppress a removed
gitlink or turn a protected rename into an unreported deletion.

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

## Offline signed attestations (pilot)

An optional adapter wraps a trusted commit-gate full-pass report in an
in-toto Statement v1 with a **CloneParity-specific predicate**, signed
using DSSE pre-authentication encoding and Ed25519 via OpenSSL.
The Python core remains dependency-free; this adapter requires a trusted
OpenSSL 3.x executable. It supports a single pinned public key, not
Sigstore keyless identity, a transparency log, KMS or HSM integration.

The controller must transfer its **own authenticated run result** to a
separate signer. Never sign a JSON file supplied by candidate code or
give the candidate access to the private key. Schema validation cannot
establish report origin. The signer trusts its runtime, filesystem,
clock and report transport. Supply --subject and --run-id together to commit-gate when producing
the original report for signing. The signer requires both values in
the report to match its independent controller-supplied pins, alongside
base, candidate, policy and version. Never relabel an old run. Freshness
bounds time since signing, not time since the command actually ran.
A signature does not establish sandboxing or complete correctness.

Generate an Ed25519 key in the trusted signing environment (example only):

    openssl genpkey -algorithm ED25519 -out private.pem
    chmod 600 private.pem
    openssl pkey -in private.pem -pubout -out public.pem
    openssl pkey -pubin -in public.pem -outform DER | openssl dgst -sha256

Keep the private key outside the candidate runner; use the hexadecimal
SHA-256 of the public DER key as the independently distributed key ID.
The module uses an unencrypted PEM key in a private temporary directory,
removing it on completion; use only a trusted signer host and its
filesystem permissions. It does not promise secure erasure.

Sign with:

    python -m cloneparity.attestation sign --input evidence.json --key private.pem --key-id KEY_SHA256 --subject REPOSITORY_ID --base BASE_OID --candidate CANDIDATE_OID --policy POLICY_SHA256 --run-id TRUSTED_RUN_ID --version EXPECTED_VERSION --boundary EXPECTED_BOUNDARY > envelope.json

Verify on another trusted host with the same independently supplied
identity pins, public.pem instead of private.pem and the verify action:

    python -m cloneparity.attestation verify --input envelope.json --key public.pem --key-id KEY_SHA256 --subject REPOSITORY_ID --base BASE_OID --candidate CANDIDATE_OID --policy POLICY_SHA256 --run-id TRUSTED_RUN_ID --version EXPECTED_VERSION --boundary EXPECTED_BOUNDARY --max-age 3600

A verification failure exits 2. A verified predicate contains the digest
of the original report, not its contents. Retain the report if audit
requires checking that digest. Verify all pins from the controller,
never derive them from the envelope itself. No automatic trust,
key rotation or revocation distribution is provided.

References: [in-toto Statement](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md),
[DSSE protocol](https://github.com/secure-systems-lab/dsse/blob/master/protocol.md),
[OpenSSL pkeyutl](https://docs.openssl.org/3.3/man1/openssl-pkeyutl/).

## Linux OCI executor (experimental pilot)

A reviewed commit-gate policy may include an executor object:

    "executor": {
      "kind": "docker-linux",
      "image": "registry.example/ci/python@sha256:FULL_64_HEX_DIGEST",
      "docker_path": "/usr/bin/docker",
      "memory_mib": 2048,
      "work_mib": 512,
      "cpus": 2,
      "pids": 128
    }

This is a policy fragment; keep the other required fields. Review the
image digest independently and install that image before execution. No
image is implicitly pulled and no host setup command is allowed. The
image must contain /bin/sh, cp, the toolchain and required dependencies.
Images declaring persistent volumes are refused. Requires a modern local
Linux Docker daemon on the Unix socket, with normal security profiles.

The trusted host wrapper uses an isolated Python interpreter and absolute
script path. A single read-only bind exposes the private proof checkout,
not the original repository; submounts are disabled. The candidate runs
as nonroot with a read-only root filesystem, no network except loopback,
all capabilities dropped, no-new-privileges, bounded CPU/memory/PIDs and
ephemeral writable workspace/tmpfs. Host variables are not passed into the
container. Candidate output is discarded in this pilot; successful daemon
exit state and removal are required for a passing verdict. Infrastructure
uncertainty is inconclusive. Timeouts attempt container removal; use a
disposable runner with external cleanup of pilot-labelled containers after
hard interruption. Signed evidence pins the execution boundary.

This adapter is not a VM and relies on a trusted daemon, kernel, image,
controller, executable and runner. No independent penetration testing is
claimed. Never expose signing keys or write credentials to the candidate.
The OCI CI job uses a controlled fixture and tests actual restrictions
and cleanup. Mocked daemon tests do not establish kernel isolation.

## Scale measurement and complete-chain acceptance

The reproducible `benchmarks/commit_gate_scale.py` benchmark creates a real
bare Git repository with a generated tree of up to one million tracked
paths and verifies every returned changed path against known ground truth.
Run `python benchmarks/commit_gate_scale.py --files 1000000 --runs 5`.
Local Linux / Python 3.13.5 / Git 2.47.3 results (five measured runs per
case, one excluded warmup): median 9.714 ms for one changed file, 8.852 ms
for 100, and 15.932 ms for 1,000. These measure **committed delta extraction
only**, not working tree capture, checkout, dependency analysis or builds.
Generated files share two tiny blobs; this is not a real enterprise workload.
The benchmark executes no project tests.

The dedicated Docker CI fixture now additionally exercises the complete
commit-gate CLI through an actual successful isolated command, signs and
verifies its actual report, then checks a failing committed candidate and a
blocked committed evaluator modification. The package smoke test includes the
enterprise CLI and modules. This is a controlled end-to-end fixture, not a
production security certification.

After the bounded-reader and explicit diff-option fix, the same generated
million-path benchmark was rerun on Linux: 10.847 / 10.658 / 20.643 ms
median for 1 / 100 / 1000 changes, respectively (five measurements per case,
one warmup excluded). All 18 comparisons matched the expected paths.
This is a robustness trade-off, not a claimed performance improvement.

A refused protected Python edit now also includes a compact structural audit
of the exact approved-base and candidate Git blobs. It does not read working
file contents or run candidate code. New review signals are advisory only;
changes remain refused regardless of audit result. Other languages still
require independent review without this Python AST explanation.
