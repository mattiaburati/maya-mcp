# Posing and kinematic checks

Anatomical plausibility and rig limits take priority over literal prompt chasing. If a requested pose cannot be reached without unnatural twist, hyperextension or breaking limits, redistribute motion through parent joints (pelvis, spine, clavicle) or report the constraint instead of forcing extreme channel values.

## 1. Inspect axes and limits before posing

```python
from maya_review import pose
result = pose.inspect(["|Controls|COG_CTRL", "|Controls|Chest_CTRL", "|Controls|L_Elbow_CTRL"])
```

- Read `keyable`, `limits`, `attr_limits`, `rotate_order`, `gimbal_axis`, `world_axes`, `bone_axis` (`twist_axis` vs `swing_axes`) and `preferred_angle` before editing.
- Never guess local rotation axes or stack compensatory rotations on wrong axes. If a test move bends the wrong way, stop, inspect the result and verify the axis before any further edit. Respect the user’s undo policy.
- Keep edits on unlocked `keyable` channels. Do not key hidden secondary axes on 1-DOF hinge controls (elbows, knees, fingers).

## 2. Pose root-to-tip

- Work from root to extremities: ground contacts / `COG` / pelvis, then spine and chest, then clavicles and neck, then limbs and head, then hands/fingers.
- Distribute large turns across the chain rather than loading one joint (e.g. split a 90° look-back across pelvis, spine segments, chest, neck and head).
- Unless stylized or explicitly requested, treat these as rough human comfort budgets:
  - Knee / elbow: 1-DOF flexion (~0–145°), near-zero secondary axes, never bend backward, keep at least ~5–10° bend in IK to avoid straight-lock pop.
  - Neck + head combined: ~65–75° yaw, ~45° pitch, ~35° roll; split across neck and head.
  - Spine: ~10–20° per segment rather than a sharp kink on one control.
  - Clavicle: engage clavicle elevation/protraction whenever raising an arm above ~90°.
  - Forearm / wrist / ankle: avoid >75° axial twist on a single control.

## 3. Audit numerically and visually

```python
from maya_review import pose
result = pose.audit(
    ["|Controls|Neck_CTRL", "|Controls|L_Shoulder_CTRL", "|Controls|L_Elbow_CTRL"],
    start=0, end=48,
    chains=[["|root|L_Shoulder", "|root|L_Elbow", "|root|L_Wrist"]],
    limits={"|Controls|L_Elbow_CTRL": {"rotateY": [0, 145]}},
)
```

- `pose.audit` is read-only and evaluates without scrubbing the timeline. Omit `start`/`end` to check the current frame only.
- Review any `limit_violations`, `non_keyable_edits`, `gimbal_risk`, `euler_flips`, `high_rotation`, `high_twist`, `straight_lock`, `stretch_pct` or `pole_flips`.
- Verify poses from multiple cameras with `capture_viewport` (`camera=["persp", "front", "side"]`, plus `preset="skeleton"` when checking joint twist or limb plane alignment). One perspective angle hides depth errors and axial twist.
