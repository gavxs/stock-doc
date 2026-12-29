# MIRA VESPER: progress log

Read this first when resuming in a new session. Newest entry at the bottom.

## Status
- Current: Stage 0 (audit and plan). Stages 1-7 not started. Nothing approved yet.
- Rule: no stage begins until the user approves the one before it.

## Verified, 2026-12-29 (cloud container)
- 4 CPU cores, 15 GB RAM, about 60 GB free disk, no GPU.
- Python 3.13, ffmpeg 6.1.1. Blender 5.3.1 installs from PyPI (`pip install bpy==5.3.1`).
- Cycles CPU: 27 s for one trivial object, 1920x1080, 64 samples.
- EEVEE runs under `xvfb-run` on software OpenGL: 73 s at 1920x1080, default samples;
  about 10 s per frame at 960x540, 16 samples.
- OpenUtau source (commit d2aa75d, MIT) has an "EN to JA" phonemizer, "JA VCV & CVVC"
  phonemizer, and a Linux x64 worldline library. Not built or run yet.

## Not available
- No base mesh, voicebank, HDRI, or scanned assets on this machine.
- No user computer shared with this session.

## Open items
- CHiAKi voicebank: availability, type (VCV or not), license, and compatibility unverified.
- Base mesh from the user (VRoid export, adult proportions).
- Where final frames will be rendered.

## Update, 2026-12-29 (later)
- Network: user allowed huggingface.co, us.aws.cdn.hf.co, download.blender.org, polyhaven.com,
  api.polyhaven.com, dl.polyhaven.org on the Default environment.
- CHiAKi VCV v1.2 verified; findings and limits in PLAN.md. Not yet heard or rendered.
- OpenUtau core and phonemizers build here with .NET 10 (`apt-get install dotnet-sdk-10.0`,
  `dotnet build OpenUtau.Plugin.Builtin`), 0 errors. No audio rendered yet.
- Poly Haven API works: 1,088 HDRIs, 878 textures, 522 models. Useful: urban_alley_01,
  exterior_aircon_unit, modular_electricity_poles, modular_electric_cables, rollershutter_*,
  water_manhole_cover, tatami_mat. No assets downloaded yet.
- Next: user approves plan and supplies the VRoid export, then Stage 1.
