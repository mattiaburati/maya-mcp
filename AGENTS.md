# Repository agent instructions

Before changing the server, bridge, instance registry or agent skill, read
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). Keep the two-tool design, the
no-retry/no-rollback rules and `PROTOCOL_VERSION` handling described there.
Run the tests after changes and update the "Verified in Maya" section only with
checks that were actually performed in a live Maya session.

Keep the default skill and MCP schemas compact. Put task-specific examples under
`skills/maya-mcp/references/`. Maya code must not import Pillow or MCP. Use
`maya_review.images` only from the frontend. Check status locally after timeouts.
Keep result reads local and historical. Cache structural data only and verify
invalidation after changes to the rig inventory.

For distribution changes, keep the setup and upgrade steps in the README and
changelog in sync. Test Windows scripts in a disposable clone. Keep the release
version in `maya_mcp_bridge.__version__` separate from the protocol version.
