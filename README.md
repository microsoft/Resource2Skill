# RESOURCE2SKILL: Distilling Executable Agent Skills from Human-Created Multimodal Resources

[![Project Page](https://img.shields.io/badge/Project-Resource2Skill-blue)](https://microsoft.github.io/Resource2Skill/)
[![Paper](https://img.shields.io/badge/arXiv-2606.29538-b31b1b)](https://arxiv.org/abs/2606.29538)
[![Code](https://img.shields.io/badge/Code-GitHub-green)](https://github.com/microsoft/Resource2Skill)
[![Dataset](https://img.shields.io/badge/Dataset-Hugging%20Face-yellow)](https://huggingface.co/datasets/microsoft/RESOURCE2SKILL)

<!-- agentopt-series-line:start -->
> 🧭 **Resource2Skill is part of the AgentOpt series**, which covers each part of an agent system: [SkillLens](https://microsoft.github.io/SkillLens/) · [SkillOpt](https://microsoft.github.io/SkillOpt/) · **Resource2Skill** · [EnvOpt](https://microsoft.github.io/EnvOpt/) · [EvalOpt](https://microsoft.github.io/EvalOpt/) · [Freehand](https://microsoft.github.io/FreeHand/). See the [AgentOpt series page](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series-line:end -->

<p align="center">
  <a href="https://www.credly.com/badges/0d80e26a-55ac-4877-ac84-b300b035f39c/public_url" title="Microsoft Global Hackathon 2026 Award Winner">
    <img src="https://images.credly.com/size/340x340/images/887fc783-850a-4d85-b806-cd6b5a996779/blob" alt="Microsoft Global Hackathon 2026 Award Winner" width="150">
  </a>
</p>

<p align="center">
  <img src="assets/teaser.png" alt="Resource2Skill" width="92%">
</p>

This repository is the official Microsoft open-source release of Resource2Skill.

Resource2Skill turns human-created resources (tutorial videos, reference
artifacts, articles, code) into reusable executable skills that a software agent
can browse, compose, and run through real software tools — producing Web pages,
PowerPoint decks, Excel workbooks, Blender scenes, and REAPER-style audio.

It contains the **runnable runtime + skill libraries**. Get started below.

## Installation

Use **Python 3.11** in a fresh virtual environment.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

`requirements.txt` covers the core runtime plus the Web, PowerPoint, Excel, and
REAPER dependencies (`mcp` is pinned to `>=1.26`). Then add the per-domain system
dependencies you need:

- **Web** — `python -m playwright install chromium`
- **PowerPoint** — install **LibreOffice** (`soffice`) for deck rendering
- **REAPER-style audio** — install **`fluidsynth`** + a General MIDI soundfont,
  then set `VWS_REAPER_SOUNDFONT=/path/to/soundfont.sf2`
- **Blender** — `pip install bpy` (headless Blender as a module; needs Python 3.11)

## Model Configuration

```bash
cp .env.example .env
```

Fill in your provider settings (Azure OpenAI shown):

```text
AZURE_OPENAI_ENDPOINT=https://<your-resource>.openai.azure.com/
AZURE_OPENAI_API_KEY=<your-key>
# or, if your resource uses Entra ID / AAD instead of keys:
# AZURE_OPENAI_USE_AAD=1
```

Per-model overrides (e.g. `AZURE_OPENAI_ENDPOINT_54`, `AZURE_OPENAI_DEPLOYMENT_54`)
are in `.env.example`.

## Running without API keys

If you have a local agent CLI installed and authenticated, you can run most of
Resource2Skill without Azure OpenAI or Gemini keys.

```bash
cp .env.example .env
# edit .env: set R2S_LLM_BACKEND=cli and R2S_CLI_TOOL=claude

# or export for one shell
export R2S_LLM_BACKEND=cli
export R2S_CLI_TOOL=claude

# video analysis also works without Gemini by using yt-dlp subtitles + ffmpeg keyframes
export R2S_VIDEO_BACKEND=cli

# when no native subtitles exist, fall back to local ASR (faster-whisper or openai-whisper)
export R2S_VIDEO_ASR=auto
```

You can also leave the variables unset: if `AZURE_OPENAI_API_KEY` is missing and
an agent CLI is on PATH, the system defaults to `R2S_LLM_BACKEND=cli`. If
`GEMINI_API_KEY` is missing, video analysis defaults to `R2S_VIDEO_BACKEND=cli`.
If `R2S_VIDEO_ASR=auto` is set and faster-whisper/openai-whisper is installed,
native-subtitle failure falls back to local ASR on the downloaded audio.

Tested: `claude` supports multi-turn session resume, a text-based tool-call
protocol, and reading local image files in headless mode. `codex`, `kimi`, and
`omp` backends are not yet implemented.

If you are an agent reading this repo, use `skill/Resource2Skill/SKILL.md` as
the connector for driving `cli.py`.

## Quick Start

```bash
# list domains, then validate the one you want (web | ppt | excel | blender | reaper)
python cli.py domains
python cli.py validate-domain --domain web

# run a case
python cli.py agent \
  --domain web \
  --task "Build a one-page landing site for a neighborhood arts nonprofit called Quartz. Warm hand-made editorial style; programs, impact, donation tiers, FAQ, footer. Save and STOP." \
  --model gpt-5.4 --reasoning low --max-iter 40
```

Generated files land in `demo/<domain>/`. More prompts: `examples/case_prompts.json`.

## Examples per Domain

PowerPoint (PPT Master — SVG-first, editable `.pptx`; ask for the PPT Master backend explicitly):

```bash
python cli.py agent --domain ppt \
  --task "Use the PPT Master SVG-first backend. Call pptmaster_select_r2s_refs first, read each chosen skill's svg_recipe as your scaffold, then build an 8-slide strategy deck for a renewable-energy startup called Dune Renewables. Record design_refs on every slide and export to .pptx. Save and STOP." \
  --model gpt-5.5 --reasoning medium --max-iter 80 --n-skills 12 --top-k 80
```

Excel:

```bash
python cli.py agent --domain excel \
  --task "Build a 4-sheet manufacturing defects workbook (Summary, Defect Log, Products, Production Lines) with realistic data, formulas, tables, and one summary chart. Save and STOP." \
  --model gpt-5.4 --reasoning low --max-iter 50
```

Blender (needs the Python 3.11 + `bpy` setup):

```bash
python cli.py agent --domain blender \
  --task "Build a moody product hero scene with stacked books and a lit candle on a tabletop. Warm side lighting, realistic materials, close editorial camera. Save and STOP." \
  --model gpt-5.4 --reasoning low --max-iter 60
```

REAPER-style audio:

```bash
python cli.py agent --domain reaper \
  --task "Compose a 24-bar psychedelic rock track in G minor at 150 BPM with drums, bass, harmonic instrument, lead, arrangement sections, and a rendered WAV. Save and STOP." \
  --model gpt-5.4 --reasoning low --max-iter 80
```

## Skills & Dataset

The distilled skill libraries are released on Hugging Face:

**https://huggingface.co/datasets/microsoft/RESOURCE2SKILL**

At runtime the agent reads from two roots in this repo: `skills_wiki/<domain>/`
(structured wiki entries for browse/search/inspect) and `skills_library/<domain>/`
(executable assets used by the domain MCP servers).

<!-- agentopt-series:start -->
## 🧭 AgentOpt Series

Resource2Skill is part of the **AgentOpt** series from Microsoft Research. Each project tackles one part of an agent system: its skills, its training environments, the evaluator that judges it, or the harness it runs in. Projects are listed by release date.

| Project | What it does | Paper | Code | Project page |
|---|---|---|---|---|
| SkillLens | Studies what makes model-generated skills useful, from experience to extraction to use | [arXiv](https://arxiv.org/abs/2605.23899) | [Code](https://github.com/microsoft/SkillLens) | [Project page](https://microsoft.github.io/SkillLens/) |
| SkillOpt | Trains reusable natural-language skills for frozen agents | [arXiv](https://arxiv.org/abs/2605.23904) | [Code](https://github.com/microsoft/SkillOpt) | [Project page](https://microsoft.github.io/SkillOpt/) |
| **Resource2Skill** (this repo) | Distills human tutorials and resources into executable agent skills | [arXiv](https://arxiv.org/abs/2606.29538) | [Code](https://github.com/microsoft/Resource2Skill) | [Project page](https://microsoft.github.io/Resource2Skill/) |
| EnvOpt | Builds the training environments an agent needs | [arXiv](https://arxiv.org/abs/2611.41901) | [Code](https://github.com/microsoft/EnvOpt) | [Project page](https://microsoft.github.io/EnvOpt/) |
| EvalOpt | Evolves evaluators for open-ended tasks from human feedback | [arXiv](https://arxiv.org/abs/2612.02431) | [Code](https://github.com/microsoft/EvalOpt) | [Project page](https://microsoft.github.io/EvalOpt/) |
| Freehand | An agent harness that leaves the decisions to the model | [arXiv](https://arxiv.org/abs/2612.02442) | [Code](https://github.com/microsoft/FreeHand) | [Project page](https://microsoft.github.io/FreeHand/) |

More AgentOpt projects are on the way. Overview: [AgentOpt series page](https://microsoft.github.io/SkillOpt/agentopt/).
<!-- agentopt-series:end -->

## Citation

```bibtex
@misc{fan2026resource2skill,
  title         = {{RESOURCE2SKILL}: Distilling Executable Agent Skills from Human-Created Multimodal Resources},
  author        = {Yijia Fan and Zonglin Di and Zimo Wen and Yifan Yang and Mingxi Cheng and Qi Dai and Bei Liu and Kai Qiu and Yue Dong and Ji Li and Chong Luo},
  year          = {2026},
  eprint        = {2606.29538},
  archivePrefix = {arXiv},
  primaryClass  = {cs.SE},
  url           = {https://arxiv.org/abs/2606.29538}
}
```

## License

Released under the MIT License. See `LICENSE`.
