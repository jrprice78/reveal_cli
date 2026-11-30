# Contributing

Contributions are welcome: bug fixes, support for new camera models or API changes, and documentation improvements.

## How to contribute

1. **Fork** this repository and create a branch for your change.
2. Make your change. Keep `reveal.py` a single file with no dependencies beyond `requirements.txt`.
3. Run the test suite: `pip install ".[test]"` then `pytest`. It uses a fake Reveal API (`tests/fake_reveal.py`), so it needs no account. Add or update tests for what you change.
4. Test it against your own Reveal account too. Use `--dry-run`, previews and `--limit 1` before anything that changes cameras or deletes photos.
5. **Open a pull request** against `main` describing what changed and how you tested it.

Every pull request runs the tests automatically on GitHub. All pull requests are reviewed, and every merge into `main` requires approval from the maintainer (@jrprice78). Direct pushes to `main` are blocked.

## Please don't commit

- Sign-in tokens (`tokens.json`) or anything from `~/.config/reveal-cli/`
- Network captures (`.har` files): they contain live tokens and personal account details
- Real camera IDs, photo IDs, GPS coordinates, photos or account details, in code, tests or examples. Use placeholders such as `860000000000001` and `45.12345, -90.12345`.

## API changes

This tool uses an undocumented API. If you find a new endpoint or a changed request format, describe it in the pull request with the request shape only. Remove every token, signed URL and personal value first.

By contributing, you agree that your contributions are licensed under the PolyForm Noncommercial License 1.0.0 in `LICENSE.md`, the same terms as the rest of the project.
