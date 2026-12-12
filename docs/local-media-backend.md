# Isolated long-form media-generation option

The long-form YouTube workflow can optionally use the local sd.cpp adapter for still images when its existing stock and licensed visual sources are exhausted. This is separate from blog-to-video.

## Engine and model

Install Open Generative AI on a compatible Windows or Linux machine, then use Settings → Local Models to install the sd.cpp inference engine and download a compatible model. The engine binary and model weights are separate downloads. A standalone `sd-cli` and compatible model file can also be used without installing the desktop UI.

The app stores its engine under its Electron user-data directory in `local-ai/bin` and model weights in `local-ai/models`. Read exact paths from the Local Models interface; do not assume a fixed Windows user-data directory.

A real non-publishing image smoke test is being run separately in the public `astro-blog` repository, using CPU sd.cpp and a quantized DreamShaper LCM model. This validates the shared renderer's adapter, but does not change the long-form production workflow or its execution host.

## Independent long-form switch

The long-form renderer reads only these AI-GEMS-specific settings:

| Variable | Purpose |
| --- | --- |
| `AI_GEMS_LONGFORM_SDCPP_ENABLED` | Must be `true` to opt in |
| `AI_GEMS_LONGFORM_SDCPP_BINARY` | Full path to `sd-cli` on the long-form runner |
| `AI_GEMS_LONGFORM_SDCPP_MODEL` | Full path to a compatible local model file |
| `AI_GEMS_LONGFORM_SDCPP_MAX_DIMENSION` | Optional maximum edge; default 768 |
| `AI_GEMS_LONGFORM_SDCPP_STEPS` | Optional sampling steps; default 15 |
| `AI_GEMS_LONGFORM_SDCPP_CFG_SCALE` | Optional guidance scale; default 7.0 |
| `AI_GEMS_LONGFORM_SDCPP_SAMPLING_METHOD` | Optional sampler; default `euler_a` |
| `AI_GEMS_LONGFORM_SDCPP_SCHEDULER` | Optional model-specific scheduler |
| `AI_GEMS_LONGFORM_SDCPP_TIMEOUT_SECONDS` | Optional per-scene timeout; default 300 seconds |

The long-form workflow passes these repository Actions variables to the render process. They are unset by default. Its current GitHub-hosted Ubuntu runner cannot see model/binary paths on a personal Windows PC. Do not enable the flag until a runner with local `sd-cli` and model files is provisioned.

## Preserved long-form controls

This option only changes the source of a fallback scene still. It does not alter the 10-minute-plus video requirements, presenter/MuseTalk flow, Kaggle quota guard, unique visual registry, thumbnail checks, channel mapping, publication schedule, YouTube OAuth, live-publish gate, upload verification, or social handoff. The default remains the current stock/licensed-media plus original-editorial-art pipeline.

The long-form workflow uses `AI_GEMS_LONGFORM_SDCPP_ENABLED`; the short-form workflow uses `BLOG2VIDEO_SDCPP_ENABLED` together with `BLOG2VIDEO_SHORTFORM_ONLY=true`. Neither pipeline can activate the other's switch accidentally.

The adapter compile/contract test runs as a separate preflight step. It does not generate media, access model weights, or touch credentials. The new image smoke test runs separately in the public astro-blog repository, never as part of the scheduled long-form publishing job.

## Video generation is intentionally separate

Wan2GP is not inserted into the current production render path. It requires an independently operated CUDA/ROCm GPU host and a functioning local/remote service. A desktop UI or a free hosted-model catalogue is not itself a persistent, zero-cost CI inference endpoint. The existing long-form presenter remains on its current MuseTalk/Kaggle route, and the short-form system remains footage-first.

Run the adapter contract tests from the checked-out astro-blog directory: `python scripts/test_local_image_backend.py`.
