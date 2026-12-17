# Changelog

## Unreleased

- Bundled maya-animation and maya-uv alongside maya-mcp in clones and ZIPs.
  See [Agent skills](README.md#agent-skills) for optional setup and updates.
- Added read-only pose checks and MeshQuery-inspired seam planning with
  optional Blender unwraps and 3D checker previews. No MCP protocol changes.

## 2.2.0 (2026-12-12)

This release includes the animation review work developed in 2.1. The previous
public version was 2.0.0. Both MCP tools keep their names.

### Upgrading from 2.0.0

Save your work, close Maya and the MCP client, then open PowerShell in a clean
Windows clone on `main`. Run the second command only after a successful pull.

```powershell
git pull --ff-only origin main
.\install.bat
```

Reopen Maya, start the bridge and restart the client. The bridge now uses
protocol 4 and the server needs Pillow. Existing paths still work. For later
Windows updates, double-click `update.bat`. See the [update guide](https://github.com/mattiaburati/maya-mcp#updating)
for ZIP, macOS and Linux installations.

### Changes

- Review an animation with numbered contact sheets, selected frames, multiple
  cameras, trails, crops, A/B comparisons or a local silent WebM playblast.
- Inspect rigs, motion and skin weights. Trace upstream and downstream connections
  through Maya's dependency graph.
- Reuse structural rig inventories within an open scene. Structural edits
  invalidate the cache. Channel state and pose are read live.
- Read selected fields, page through large results and compare saved reports
  locally by ID. Saved reports are historical snapshots.
- Track long operations by job name and recover results after a timeout.
  Guard edits against scene switches and node replacement.
- Install and update on Windows with `install.bat` and `update.bat`. Run
  `src/maya_mcp_server.py --diagnostics` with the server interpreter to compare
  registered bridge and server versions.

## 2.0.0 (2026-12-10)

First public release of this rewrite. It introduced `execute_python`,
`capture_viewport`, authenticated local bridges, multi-instance selection
and protocol 3.
