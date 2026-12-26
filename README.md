# LocalExile Archives

[Visit Archives](https://localexile.evrywiki.dev) for LocalExile implementation progress,
historical timelines, guides, Item Inspector and Stat Explorer.

To try the [website preview](website/README.md), run `python website/preview.py`
from this folder. The preview runs locally with fictional rules and test results.

This repository maintains the **community mod catalogue v1 for server and dual-side LECE mods**. It contains the
[format](catalogue/README.md), [author guide](catalogue/AUTHORS.md),
[schema](catalogue/catalogue.schema.json), [example snapshot](catalogue/examples/catalogue.json),
the [discovery and publication workflow](catalogue/MAINTAINERS.md) and offline checks.
Publication is off by default. Once activated, the generated `catalogue` branch serves
[catalogue.json](https://raw.githubusercontent.com/LocalExile/Archives/catalogue/catalogue.json)
to Waypoint. The existing website runs separately.

## Where mods come from

[LocalExile-Mods](https://github.com/LocalExile/LocalExile-Mods) remains the official
collection. Independent authors keep their own repositories and releases. The
`localexile-mod` topic requests discovery when indexing is enabled. Authors can check
a repository with the same rules before opting in.

[Waypoint](https://github.com/LocalExile/Waypoint) reads the community snapshot separately
from the official index. Inclusion confers no official status, endorsement, code review
or safety certification. Community code can run on your machine.
Community listings never count toward LocalExile core parity.

## Roadmap

Future work includes an optional author template, website search and author pages
using the same public snapshot.

See [Contributing](CONTRIBUTING.md) for local tests and the content policy.
For security concerns, follow the [private reporting instructions](SECURITY.md).

## License

The original Archives software, documentation, catalogue schema and examples are
available under the [MIT License](LICENSE). Independently published mods and
third-party content retain their own licenses.
