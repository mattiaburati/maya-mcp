# Repository agent instructions

Before changing the server, bridge, instance registry or agent skill, read
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). Keep the two-tool design, the
no-retry/no-rollback rules and `PROTOCOL_VERSION` handling described there.
Run the tests after changes and update the "Verified in Maya" section only with
checks that were actually performed in a live Maya session.
