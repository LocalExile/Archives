# LocalExile Archives

[Visit Archives](https://localexile.evrywiki.dev) for LocalExile implementation progress,
historical timelines, guides, Item Inspector and Stat Explorer.

This repository starts with the **community server mod catalogue v1**. It contains the
[format](catalogue/README.md), [author guide](catalogue/AUTHORS.md),
[schema](catalogue/catalogue.schema.json), [example snapshot](catalogue/examples/catalogue.json),
the [discovery job](catalogue/MAINTAINERS.md) that generates snapshots, and offline checks.
The existing website runs separately. This repository has no live feed or deployment.

## Where mods come from

[LocalExile-Mods](https://github.com/LocalExile/LocalExile-Mods) remains the official
collection. Independent authors keep their own repositories and releases. The
`localexile-mod` topic will let them request discovery once indexing opens. Until then
authors can already check a repository with the same rules.

[Waypoint](https://github.com/LocalExile/Waypoint) and Archives will read the same snapshot
so players can compare authors, releases, requirements and documentation before choosing a mod.
Listings do not imply review or endorsement. Community code can run on your machine.
Community listings never count toward LocalExile core parity.

## Roadmap

Start with source-aware updates in Waypoint, then add discovery, author templates and a
versioned feed. Search, author pages, getting started guides and opening a listing in
Waypoint follow. Collections and custom league experiences are longer-term ideas.

See [Contributing](CONTRIBUTING.md) for local tests and the content policy.
For security concerns, follow the [private reporting instructions](SECURITY.md).

## License

The original Archives software, documentation, catalogue schema and examples are
available under the [MIT License](LICENSE). Independently published mods and
third-party content retain their own licenses.
