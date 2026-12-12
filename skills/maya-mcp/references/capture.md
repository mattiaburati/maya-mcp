# Viewport review

Use `capture_viewport`. Query `cmds.getPanel(type="modelPanel")` if needed. All ranges include both endpoints.

- Default returns the current frame as one JPEG. A range samples up to 12 numbered frames into one sheet.
- For a close look request `frames=[9,10,11]` with `mode="sequence"`. Use strictly increasing integers. Maximum 12 images, 8 megapixels total before pairing. Sheets allow up to 24 tiles across at most four cameras.
- `preset` accepts `mesh`, `wireframe`, `skeleton` or `silhouette`. Omit to keep panel settings.
- `focus` crops visible bounds of up to six DAG nodes, using the same crop across time and both takes. It cannot reveal offscreen geometry. `trails` projects up to six transform paths into each camera pose. It samples every integer frame between the first and last image, up to 600 frames. White squares mark supplied `plants` windows.

```json
{"panel":"modelPanel4","camera":["persp","front"],"start_frame":0,"end_frame":48,"preset":"mesh","focus":["Body"],"trails":["L_Toe","COG"],"plants":{"L_Toe":[[0,6],[35,48]]},"job":"jump_a"}
```

For A/B repeat the same request after the edit, replacing `job` with `compare:"jump_a"`. Add `overlay:true` for a 50% blend. Use a new job name to retain B. Compare only matching image captures within one open scene.

```json
{"panel":"modelPanel4","mode":"animation","camera":"persp","start_frame":0,"end_frame":48,"job":"jump_video","timeout":90}
```

Animation returns a temporary silent WebM path, inclusive range and scene fps. One camera, up to 600 frames, no trails, crop or comparison. Use a video reader only if available and authorized. Some readers upload local files. A path alone provides no visual evidence. For local-only analysis use the sheet and selected frames.

Pass a fresh `job` to retain images or recover a timed-out capture with `execute_python(job="jump_video")`. This reads local progress or the final output without executing again. Temporary artifacts expire after 24 hours.
