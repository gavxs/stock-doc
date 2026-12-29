# MIRA VESPER: production plan (v1, awaiting approval)

Every stage: build, find and fix the 3 weakest things, show results, wait for approval.

| Stage | Made in this cloud session | Needs from the user | Main risk |
|---|---|---|---|
| 1 Character | Blender 5.3.1 by script; stills in EEVEE | VRoid export (.vrm) | Highest. Hair, garments and face shading need several review rounds |
| 2 Rig | Rig, shape keys, secondary motion, short low-res tests | nothing | Skirt and tail collisions |
| 3 World | Scenes from Poly Haven (CC0) assets plus own models; stills | nothing | Few Japanese-specific scans exist; shops, signs, vending machine are custom |
| 4 Voice | OpenUtau, CHiAKi VCV, "EN to JA" phonemizer | Ear check and approval | English clarity on a Japanese bank |
| 5 Song | Arrangement, tuning, mix, stems | Pick 1 of 3 concepts | Instrument quality; sources to be cleared per sound |
| 6 Video | Shot list, animatic, scene files, render script | GPU computer for final frames | Render time |
| 7 Delivery | Checks, fixes, packaging | Final sign-off | Large-file storage |

## Render budget
- 2:30 at 24 fps = 3,600 frames.
- Cycles here: 27 s for a single trivial object at 1080p/64 samples, so 27 hours is the floor
  for 3,600 frames. A real street scene will take many times longer.
- EEVEE here: 73 s per trivial 1080p frame at default samples = about 73 hours for 3,600.
- Conclusion: stills, tests and animatic here; final frames on a GPU.
- Fallback without a GPU: locked-off shots reuse one Cycles background still with moving
  elements layered on top. Fewer moving-camera shots. This is a visible compromise.

## Voice: CHiAKi VCV v1.2 (checked 2026-12-29)
- Downloaded, SHA-256 matches. 839 aliases, 44.1 kHz mono 16-bit, single pitch F4.
- Songs may be published and sold. Credit required: "Vocal: CHiAKi".
- The bank must not be redistributed on its own: deliver a download link, never the zip or
  samples, and never commit them to git.
- CHiAKi's look must not be used as Mira's identity. CHiAKi is an orange-haired fox girl in a
  sailor-style outfit; keep Mira clearly different.
- Unverified: whether the source singer is a native Japanese speaker, and whether the UTAU
  samples are human recordings or rendered from the creator's DiffSinger AI model.
- No aliases for しぇ, じぇ, ちぇ, うぉ, ヴ, すぃ, ずぃ, っ. Words such as "she", "jet", "check"
  need blends or should be avoided in lyrics.
- Range: write the lead mostly within an octave around F4.
