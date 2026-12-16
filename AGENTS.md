# Archives repository instructions

Read README.md, CONTRIBUTING.md and catalogue/README.md first. Follow the contributor
checks and report any unrun companion checks. Keep catalogue logic under catalogue/
and automation under .github/workflows/. Use read-only permissions for contract checks.

Treat external metadata as untrusted data. Never infer official status from a manifest,
combine publishers by mod ID or use catalogue coverage as evidence for core parity.
Use synthetic fixtures. Keep website deployment and private inputs outside this repository.
Only the trusted publication job may write generated public data to the catalogue branch.
Its entire tree is catalogue.json. Keep generated snapshots, reports and state out of main.
Do not publish, run discovery or change external resources as part of local validation.
Discovery code must only read GitHub, bound every download and never extract or run mod content.
