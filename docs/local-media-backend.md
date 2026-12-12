# Isolated long-form media-generation option

The long-form YouTube workflow can optionally use the local sd.cpp adapter for still images when its existing stock and licensed visual sources are exhausted. This is separate from blog-to-video.

## Engine and model

The shared renderer uses sd.cpp and compatible local image model files. A separate real smoke test in astro-blog has successfully generated a valid image using the CPU engine and a quantized DreamShaper LCM model. This validates the adapter without running a video upload or touching YouTube credentials.

## Zero-cost production runner setup

The long-form workflow can provision the same CPU engine/model automatically on its Linux GitHub-hosted runner. The binary and model are cached by Actions, checksummed, and run only after the long-form-specific flag is enabled. Standard GitHub-hosted runners are free for public repositories.

To activate only long-form image fallback, add this Actions variable in AI-GEMS:

`AI_GEMS_LONGFORM_SDCPP_ENABLED=true`

Optional overrides:
- `AI_GEMS_LONGFORM_SDCPP_BINARY`: path to a preinstalled `sd-cli` on a self-hosted runner.
- `AI_GEMS_LONGFORM_SDCPP_MODEL`: path to a preinstalled compatible model.
- `AI_GEMS_LONGFORM_SDCPP_MAX_DIMENSION`, `AI_GEMS_LONGFORM_SDCPP_STEPS`, `AI_GEMS_LONGFORM_SDCPP_CFG_SCALE`, `AI_GEMS_LONGFORM_SDCPP_SAMPLING_METHOD`, `AI_GEMS_LONGFORM_SDCPP_SCHEDULER`, and `AI_GEMS_LONGFORM_SDCPP_TIMEOUT_SECONDS`: generation tuning.

When binary/model paths are omitted, the Linux setup helper downloads the pinned CPU engine and quantized LCM model and restores them from Actions cache. A Windows self-hosted runner must supply existing `sd-cli.exe` and model paths. The long-form flag is false by default.

Default model settings are 512 maximum dimension, 6 steps, CFG 1.5, LCM sampler, and LCM scheduler. Override these when using a different compatible checkpoint.

## Preserved long-form controls

This option only changes the source of a fallback scene still. It does not alter the 10-minute-plus video requirements, presenter/MuseTalk flow, Kaggle quota guard, unique visual registry, thumbnail checks, channel mapping, publication schedule, YouTube OAuth, live-publish gate, upload verification, or social handoff. The default remains the current stock/licensed-media plus original-editorial-art pipeline.

The long-form workflow uses `AI_GEMS_LONGFORM_SDCPP_ENABLED`; the short-form workflow uses `BLOG2VIDEO_SDCPP_ENABLED` together with `BLOG2VIDEO_SHORTFORM_ONLY=true`. Neither pipeline can activate the other's switch accidentally.

The bootstrap step is conditional and non-fatal. If download, hash validation, engine startup, or inference fails, the renderer logs the issue and uses the existing media fallback path instead.

## Video generation is intentionally separate

Wan2GP is not inserted into the current production render path. It requires an independently operated CUDA/ROCm GPU host and a functioning local/remote service. The existing long-form presenter remains on its current MuseTalk/Kaggle route, and the short-form system remains footage-first.
