# Contributing

Run Setup.cmd, then execute the test commands in README.md before submitting a pull request.
Keep each change focused and add a local fixture when fixing a provider or recovery bug.
The normal test suite must work without contacting the live streaming service.

Keep stream bytes unchanged when recovering segments. Preserve checkpoints,
respect cancellation and speed limits, and avoid adding per-segment processes.
Do not remove the route consistency between token issuance and stream requests.

For a bug report, include the app/Python versions, Windows version, relevant
redacted log, selected quality, and whether it was a new or resumed download.
Do not include stream tokens, browser profiles, personal paths, or video files.

Before a release:

1. Update VERSION and CHANGELOG.md.
2. Update dependency pins only after validating them in a fresh `.venv`.
3. Run all tests and the dependency check.
4. Add any new distributable files to release-files.txt.
5. Run tools/build_release.py and inspect the ZIP and checksum.

Contributions are licensed under the project's MIT license.
