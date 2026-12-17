# Contributing

1. Install the tools: `uv sync`, then `uv run python -m pre_commit install`. Branch from `stage`: only `stage`
   merges into `main` ([Branches](docs/reference/development-commands.md#branches)).
2. Make the change with tests. Tests follow `test_<unit>_<scenario>_<expected>` and Arrange / Act / Assert.
3. Run the checks in [Development commands](docs/reference/development-commands.md); CI runs the same ones.
4. Add an entry under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md), and update the doc page the change affects
   (with its `last_updated` date).
5. Open a pull request into `stage` using the template, or run **Actions › Create Pull Request**.

Report security problems privately: see the
[shiva-vashi security policy](https://github.com/shiva-vashi/.github/blob/main/SECURITY.md).
