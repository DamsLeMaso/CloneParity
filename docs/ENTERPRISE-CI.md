# Central CI policy and deployment pilot

A centrally reviewed JSON template can now be reused across commits. The
template deliberately has no base field. The independent controller supplies
an approved full ancestor OID, the SHA-256 of exact reviewed template bytes,
and a fresh output location outside the candidate. The binder validates the
result with the existing policy parser, requires a digest-pinned OCI
executor, and emits the generated policy SHA-256. It never executes a test
or authorizes merging. A policy and its hash are not signatures.

    python -I -m cloneparity.ci_policy --repo /runner/candidate \
      --template /trusted/policy-template.json --expect-template REVIEWED_SHA256 \
      --base APPROVED_BASE_OID --output /trusted/run/policy.json

Use the reported policy_sha256 in commit-gate with the exact tested
candidate. Do not select the base or template pin from candidate-authored
configuration. Never automatically advance the approved baseline to bypass
a protected change; the controller must enforce independent approval.
A template change must be reviewed and repinned. Neither candidate code
nor an agent should be able to modify the governance files.

## GitHub Enterprise

The example workflow at examples/enterprise/github-required-workflow.yml
is intentionally not installed as a repository workflow. Copy and adapt it
into an independently managed governance repository, pin all reviewed
values, and enforce it using an organization ruleset where available.
It handles pull_request (the tested merge commit) and merge_group,
uses read-only token permissions, disables persisted checkout credentials,
and never uses pull_request_target. Never let a candidate choose the
workflow, wheel, template, base or evaluator image. The example assumes
a public governance repository, public evaluator image, fresh Linux hosted
runner with Docker, and a published or internally mirrored reviewed wheel.
For private assets, preprovision them via a separately reviewed controller;
do not expose registry credentials to candidate execution.

The example policy-template.json has a placeholder image digest and
must be replaced with a real, independently built evaluator image. The
image should contain an immutable evaluator at /opt/evaluator/check,
required dependencies and the standard shell/copy commands. Prefer tests
shipped in the trusted image over executing candidate-provided harnesses.
A trusted harness sharing a process with malicious code is not an
adversarial correctness proof; for that, use independent external
evaluation and stronger sandboxing.

The requirements file in the governance repository should pin the exact
reviewed CloneParity wheel version and SHA-256 using pip's --hash option.
No enterprise version has been published by this example. The example
does not configure branch protection or sign the evidence. Use the
separate signer and independently verified pins described in ENTERPRISE.md.
The organization must configure a required check on the tested merge SHA,
not accept a status posted from an agent-controlled workflow.

## GitLab and Jenkins

The same commands run in an independently controlled pipeline on a
disposable Linux runner. GitLab pipeline execution policies can enforce
a separate policy project; Jenkins can use a protected pipeline definition
and preprovisioned reviewed files. Use the CI controller's exact merge
candidate and approved ancestor, bind the central template, preload the
immutable image, execute commit-gate and propagate its exit code. Archive
the report as evidence, not as a substitute for the status. Do not load
a pipeline definition, wheel or evaluator from the untrusted branch.
No live GitLab/Jenkins deployment has been tested.

References:
- https://docs.github.com/en/enterprise-cloud@latest/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
- https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target
- https://docs.gitlab.com/user/application_security/policies/pipeline_execution_policies/
