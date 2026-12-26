# Contributing to Archives

Use a focused branch from main. Describe the player or author need, include regression
cases and list the checks you ran. Use English and scoped Conventional Commits such as
`test(catalogue): cover duplicate release identities`. Keep UTF-8 text with LF endings.

## Test a change

For the website, follow the [preview and browser checks](website/README.md#checks).
Use only fictional examples. Keep deployment, feedback services and generated data
outside the website source.

### Catalogue

With Python 3.12 in a virtual environment, run from the repository root

```sh
python -m pip install -r catalogue/requirements.txt
python catalogue/validate.py catalogue/examples/catalogue.json
python catalogue/validate.py catalogue/examples/lece.json
python -m unittest discover -s catalogue -v
```

Archives owns the wire format. Update the schema, validator, author guide and fixtures
together. Keep v1 additions optional and informational. Version any new required behavior.
For contract changes copy the three shared JSON files named in the [guide](catalogue/README.md)
to a companion Waypoint branch. From this root run
`python catalogue/check_waypoint.py ../Waypoint` (adjust for your checkout).
Run Waypoint's CommunityCatalogueTests and link the two changes with their tested revisions.
Before merging, record a successful fixture comparison on the final pair of revisions.
Both repositories must remain testable independently without fetching the other.

## What belongs here

Use fictional metadata for examples. Include only work you have permission to distribute.
Record the source, license, attribution and permission for any proposed third-party material.
Keep player data, credentials, local configurations, operational records, database dumps,
game files and unreviewed extracts out of commits, issues and test output.
Follow the [security policy](SECURITY.md) to report vulnerabilities or exposed data privately.

Do not submit mod binaries or listings here. Keep releases in their source repositories.
Catalogue tests must stay offline and must never execute a mod. Discovery tests use the
fake GitHub in `catalogue/test_discover.py`. Publication tests in `catalogue/test_publication.py`
also require Git and use disposable, file-only remotes. Add a regression for each new rule
or failure mode. Keep generated data out of pull requests. Only the
[publication workflow](catalogue/MAINTAINERS.md) writes the `catalogue` branch.

Actions uses [requirements-ci.txt](catalogue/requirements-ci.txt) for both jobs that
run the validator. When changing the Python version or dependencies, review the complete
dependency set and update the SHA-256 hashes for the Linux x86-64 wheels together.
