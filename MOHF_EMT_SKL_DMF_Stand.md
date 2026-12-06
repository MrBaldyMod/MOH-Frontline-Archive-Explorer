# MOHF Frontline (Xbox) — Format status EMT / SKL / DMF
## Consolidated working status (archive)

Animation pipeline, four layers, all required:
- **SKL** — shared, named bone hierarchy (loaded first).
- **DMF** — skinned mesh with bone weights (loaded with SKL).
- **EMT** — level-specific, baked animation container (after SKL+DMF).
- **MVD** — separate: camera/vehicle/object paths, Float3 pos + quaternion keyframes, no skeleton.

Load order (LFC): `CBS/SIN → MSH/DMF/SKL → BPD+PSP → … → AEM → Audio`.

---

## EMT — Entity Motion Table  (`mof_emt.bt`, v1.0.0)

ID Bytes `00 54 4D 45`, Magic `0x454D5400`, File Mask `*.emt`.

```
Header (32B):
  Magic=0x454D5400  Version=1  Pad  EntityCount  OffA  OffB  OffC  Pad2

Section A Prolog (0x20 … OffC):
  158 variable Records: type(u16) + size(u16) + payload
    type2 (32B): X/Y/Z (fixedpoint /65536) + float Y + sin/cos heading  = WorldPos
    type9 (36B): AI/LOD config
    type5/11 (12B): misc/aux

Section C (OffC):
  LevelLoopFrames(u32) + EntityOffsets(u32[EntityCount+1])
  EntityDataBase = OffC + 4 + (EntityCount+1)*4
  Entity[i] @ EntityDataBase + EntityOffsets[i]:
    RuntimePtr(u32) + int16[3][BoneCount] SNORM16 bone quaternions
    BoneCount = (EntityOffsets[i+1] - EntityOffsets[i] - 4) / 6
    EMT bone[N]  →  SKL BoneNames[N]   (1:1, anonymous index → name)

Section B (OffB):
  SkelCount(u32) + BRecordPtrs(u32[SkelCount])
  B-record @ BRecordPtrs[i]:  [+0] RuntimeID(u32)   [+4] LEKSPtr(u32 abs)
  LEKS block @ LEKSPtr:
    Tag='LEKS' (0x534B454C)  BoneDataPtr(u32)  NextLEKSPtr(u32)  BoneCount(u32)  Pad(u32)
  BoneData @ BoneDataPtr:  count(u16) + int16[3][count] SNORM16

B-Extra (end of BRecordPtrs … OffA):  N × 12B: EntityRef(u32)+TickRef(u32)+Config(u32)

Section A Table (OffA):  Count(u32) + Count × 20B entries
```

**Verified:** header, section A/B/C layout, entity BoneCount formula, LEKS tag/structure,
BoneData layout. In level 1_1: 1033 LEKS blocks (= 1033 animation frames),
~1198 LEKS records in total, 1446 animated entities.
**LEKS quants:** 55 bones × 6 B = `int16[3]` SNORM16 (/32767) per bone.
**Unverified:** `flags >> 1` as an animation name index (assumption).

---

## SKL — Skeleton  (`mof_skl.bt`)

```
Bind-pose table: stride = 32 bytes
  28 real entries = bones 0–27 (right side + torso): real T + Q
  Bones 28–54 (left side + legs): T = (0,0,0), Q = identity   <-- source of the problem
Node struct TypeWord: bits[23:16] = index into the bind-pose table (bp_idx)
Secondary i16 block @ 0x052C … 0x0666: stride 6, SNORM16 (/32767), for bones 28–54
55 bones in total; names: spine1, uparm_R, handR, … (FK hierarchy parent/child)
```

**Verified:** stride 32, 28 real entries, TypeWord bp_idx mapping for bones 0–27.
**Unresolved (core problem):** the i16 block @0x052C is **not clearly** translations
or quaternions. The leg bones have `bone_T = 0` in the SKL, so the FK chain collapses
the legs onto the hip position. The complete leg translations are stored somewhere
that has not been correctly identified yet.
→ **Bind-pose translation of the legs: shelved as unsolvable from the accessible game files.**

PS1 predecessor for comparison (`RenderObjectRecursivelyApplyHierachyData`, RenderObject.c):
`LocalTransformMatrix = translate(parent_matrix * bone_T) * rotate(Q)`,
Child1 inherits the local matrix, Child2 the parent matrix — applied to the Xbox SKL it still
fails, because `bone_T = 0` for the legs.

---

## DMF — Skinned Mesh  (`mof_dmf.bt`)

- Skinned character mesh with bone weights; describes which vertices are attached to which bone.
- Several DMF variants share one SKL (e.g. `BM01.dmf … BM37.dmf` → `Soldier.skl`).
- **Verified:** vertex, UV and strip decode.
- Vertex stride finding (related LithTech/Xbox scheme): 28 B = Pos(12) + BoneIndex(4) + Normal(12).

---

## Skinning theory (status)

- NV2A (Xbox) does quaternion skinning in hardware: verts are **not** stored in T-pose but
  in **bone-local space** (after inv_bind).
- Rendering strictly requires quaternions:
  `v_world = animate_Q · inv_bind_Q · v_bindpose`  or  `v_world = bind_Q · v_local + bind_T`.
- Leg bones have corrupt/zero bind-pose Q in the SKL → use the **LEKS Q from the EMT** as the
  rendering pose (complete Q for all 55 bones), no T-pose reconstruction.

---

## TPK — Textures (context)

28 textures, fully verified. GR5 has a pink chroma-key background (expected).
BT02 = correct body texture for BM33.

---

## Status of the viewer work (BM33 + UHM1_1)

Recognizable soldier render achieved (arms manually moved +0.20 m outward) as a baseline.
Open render problems: shoulder gaps, broken right-knee geometry, hands,
partly wrong UV mapping. The root cause is still the SKL bind pose of the legs (see above).

## Open items (summary)
1. SKL: complete leg translations / meaning of the i16 block @0x052C.
2. EMT: verify `flags>>1` as an animation name index.
3. Bind-pose reconstruction of the legs from the game files — unsolvable so far
   (hence the RenderDoc capture approach as plan B for a *posed* figure).
