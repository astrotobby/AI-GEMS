# Isolated long-form media-generation option

The long-form YouTube workflow can optionally use the same local \`sd.cpp\` adapter for still images when its existing stock and licensed visual sources are exhausted. This is a separate opt-in from blog-to-video.

## Independent switch

The long-form renderer reads only these AI-GEMS-specific settings:

| Variable | Purpose |
| --- | --- |
| \`AI_GEMS_LONGFORM_SDCPP_ENABLED\` | Must be \`true\` to opt in |
| \`AI_GEMS_LONGFORM_SDCPP_BINARY\` | Full path to \`sd-cli\` on the long-form runner |
| \`AI_GEMS_LONGFORM_SDCPP_MODEL\` | Full path to a compatible local model file |
| \`AI_GEMS_LONGFORM_SDCPP_MAX_DIMENSION\` | Optional maximum edge; default 768 |
| \`AI_GEMS_LONGFORM_SDCPP_STEPS\` | Optional sampling steps; default 15 |
| \`AI_GEMS_LONGFORM_SDCPP_TIMEOUT_SECONDS\` | Optional per-scene timeout; default 300 seconds |

The long-form workflow passes these repository Actions variables to the render process. They are unset by default. The existing workflow runs on GitHub-hosted Ubuntu, so local paths on a personal Windows PC are not visible to it. Do not enable the switch until a runner with the binary and model installed is configured.

## Preserved long-form controls

This option only changes the source of a fallback scene still. It does not alter the 10-minute-plus video requirements, presenter/MuseTalk flow, Kaggle quota guard, unique visual registry, thumbnail checks, channel mapping, publication schedule, YouTube OAuth, live-publish gate, upload verification, or social handoff. The default remains the current stock/licensed-media plus original-editorial-art pipeline.

The long-form workflow uses \`AI_GEMS_LONGFORM_SDCPP_ENABLED\`; the short-form workflow uses \`BLOG2VIDEO_SDCPP_ENABLED\` together with \`BLOG2VIDEO_SHORTFORM_ONLY=true\`. Neither pipeline can activate the other's switch accidentally.

## Video generation is intentionally separate

Wan2GP is not inserted into the current production render path. It requires an independently operated CUDA/ROCm GPU host and a functioning local/remote service. A desktop UI or a free hosted-model catalogue is not itself a persistent, zero-cost CI inference endpoint. The existing long-form presenter remains on its current MuseTalk/Kaggle route, and the short-form system remains footage-first.

Run the adapter contract tests from the checked-out astro-blog directory:

\`python scripts/test_local_image_backend.py\`
