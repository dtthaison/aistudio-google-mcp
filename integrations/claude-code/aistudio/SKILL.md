---
name: aistudio
description: Use when the user asks about their own Google AI Studio (aistudio.google.com) account — which models they can use and what they cost, their saved prompts, their Build apps and the prompts behind them, the Build gallery, token counts, TTS voices, making speech, images or music, editing an image, transcribing audio; video or images with Google Flow (characters, scenes, frames, extending, editing, upscaling, downloading), removing, recoloring or cutting out an object in a Flow image, splitting an image into layers, making a sticker, an editable SVG scene or 3D text and shapes (Form Fill), a parallax poster; songs with Google Flow Music (flowmusic.app); Google Flow Tools (list, read, build, change or use one); Flow credits or Colab compute units left on their accounts; Google Colab notebooks or VMs (create, run, read); chatting with the Gemini app (gemini.google.com); NotebookLM / Gemini Notebook (sources, questions, audio or video overviews, slides, quizzes, reports, research); or mentions the aistudio CLI.
---

# aistudio CLI

## Overview

`aistudio` is a CLI installed on this machine. It reads the user's **own** AI Studio account
through their saved Google session, from any directory. Use it instead of Google's public docs
whenever the question is about the user's account: the docs cannot see their models, prompts or
apps.

## Every call

1. Run `aistudio auth check --test --json` once per task.
   - `"status": "ok"` → continue.
   - `AUTH_ERROR` → stop. Tell the user to sign in by typing `! aistudio login` (it opens a
     browser). Do not run `aistudio login` yourself.
2. Add `--json` to every command and read the JSON. Never pipe human output through `head` or
   `cut`: tables and long prompts get truncated.
3. Errors print `{"error": true, "code", "message", "hint"}` and exit 1. Relay the `hint`.
4. Unsure of a flag? Run `aistudio <command> --help`. Never invent flags.

## Commands (read-only, no quota, no browser)

| Question | Command |
|---|---|
| Models, categories, prices, release dates | `aistudio models list --json [--category featured\|gemini\|gemma\|images\|video\|audio\|music\|live\|agents] [--search TEXT]` |
| One model's card | `aistudio models get <id-or-unique-prefix> --json` |
| Saved prompts/chats | `aistudio prompt list --json [--type chat\|video]` |
| One saved prompt/chat in full (title, model, system instructions, settings, every turn untruncated; attachments as types only) | `aistudio prompt get <id-or-unique-prefix> --json [--thoughts] [-o file.md [--force]]` |
| Token count | `aistudio count-tokens "text" -m <model> --json` (or `--prompt-file F`) |
| Build apps | `aistudio app list --json` |
| One app + its prompt + builder runs | `aistudio app get <id-or-unique-prefix> --json` |
| Recently opened items | `aistudio app recent --json` |
| Service incidents | `aistudio status --json [--active]` |
| Build gallery / templates | `aistudio gallery list --json [--group showcase\|template] [--tag T] [--search T]`, `aistudio gallery get <slug-or-prefix> --json` |
| Gemini app models this account can pick (read-only; minimized Chrome, free) | `aistudio gemini models --json` |
| Gemini app conversations, newest first (read-only; minimized Chrome, free) | `aistudio gemini chats [--search TEXT] --json` |
| One Gemini app conversation's turns, oldest first (read-only; minimized Chrome, free) | `aistudio gemini get <c_hex\|hex\|url> --json` |
| NotebookLM notebooks, one notebook with its sources (free, plain HTTP, no browser) | `aistudio notebooklm list [--search T] --json`, `aistudio notebooklm get <notebook> --json` |
| NotebookLM quota used and the estimated percent of each action (free) | `aistudio notebooklm usage --json` |
| Text, summary or matching passages of NotebookLM sources (free) | `aistudio notebooklm source text\|guide <notebook> <source> --json`, `aistudio notebooklm source search <notebook> "<query>" --json` |
| NotebookLM chat history, notes, products, research (free) | `aistudio notebooklm history\|note list\|product list\|research list <notebook> --json` |

JSON notes:
- A model's `pricing` is a list of `{direction, label, price_usd, up_to_tokens}`; `pricing_summary`
  holds free-text pricing.
- `command` says which CLI command runs the model.
- `models list` is cached for 1 hour; add `--refresh` for fresh data.
- `prompt get --json` gives `{id, title, type, model, system_instruction, settings, turns, modified}`.
  A turn is `{role, text, thoughts, attachments, at}`; `attachments` hold `{source, id, mime}`, never
  bytes. `thoughts` is the model's saved thinking summary (kept out of `text`). The listing's 1000
  newest prompts resolve prefixes; a full id older than that also works.

## Commands that change things (only when the user asks)

**Never put the user's text inside double quotes in a shell command**: `` ` ``, `$(…)` and `$VAR`
would run or expand. For speech, images and music, write the text to a file with your file tool and pass
`--text-file` / `--prompt-file`. For other text arguments (`app create`, `app prompt`, `--style`), use single
quotes and write each `'` as `'\''`.

| Action | Command |
|---|---|
| Star / unstar a model (saved to the account) | `aistudio models star <id> --json`, `aistudio models unstar <id> --json` |
| Download an app's code into a folder | `aistudio app export <app-id-or-prefix> <dir> --json` |
| What the last builder turn changed in an app (free; unified diff per file) | `aistudio app diff <app-id-or-prefix> [--turn N] --json` |
| How an app's current code differs from a folder (e.g. an earlier export) | `aistudio app diff <app-id-or-prefix> --against <dir> --json` |
| TTS voices (opens a hidden Chrome; no quota) | `aistudio voices list --json [--search T]` |
| Text to speech (uses quota; minimized Chrome; writes a .wav) | `aistudio generate speech --text-file <file> [--voice V] [--style S] -o out.wav --json` |
| Image (uses quota, about $0.034; minimized Chrome) | `aistudio generate image --prompt-file <file> [-m <images model>] -o out.jpg --json` |
| Edit or combine images (same price) | the same command plus `--image <file>` (repeatable) |
| Speech to text (uses quota, a fraction of a cent per short clip) | `aistudio transcribe <audio file> [--timestamps] [--diarize] [--vocabulary '<names>'] -o out.txt --json` |
| Music (uses quota, $0.04 a clip / $0.08 a song / $0.10 on `lyria-4`, up to 5 min, length said in the prompt; needs a Google AI plan; minimized Chrome; writes .mp3) | `aistudio generate music --prompt-file <file> [-m lyria-3.5\|lyria-4] -o out.mp3 --json` |
| What paid commands spent (free; local file, no browser) | `aistudio spend [--since 1h\|7d\|2026-11-01] [--command flow] --json`: `entries` (time, command, model, `status` done/timeout/failed, `credits_spent`, `max_credits`, media ids, output paths, job or project link) and `totals` per unit (`flow_credits`, `flow_music_credits`, `usd_estimate`) |
| Flow credits left (free; minimized Chrome) | `aistudio flow credits --json` (`--music` for Flow Music's own credits) |
| Every account's Flow credits and Colab compute units in one table (free; opens each logged-in profile's browser one after another for Flow; never opens a Colab sign-in) | `aistudio usage [--no-flow] [--no-colab] [--json]`: `accounts[]` (`name`, `profile`, `current`, `flow_credits`, `flow_error`, `colab_units`, `colab_rate_per_hour`, `colab_active`, `colab_error`) and `totals` (`flow_credits`, `colab_units`, `colab_rate_per_hour`, `colab_active`) |
| Chat with the Gemini app (gemini.google.com; uses the account's Gemini app daily limits, no credits, minimized Chrome; adds or continues a conversation in the user's Gemini history) | `aistudio gemini chat --prompt-file <file> [--model auto\|helium\|neon\|carbon] [--chat <c_hex\|hex\|url>] [--timeout 300] --json` -> `{"chat_id", "url", "model", "prompt", "text", "warnings"}` |
| Ask a NotebookLM notebook; the answer cites its sources (about 0.03% of the quota; joins the notebook's own chat) | `aistudio notebooklm ask <notebook> --file <file> [-s <source>] [--fresh] [--save-note T] --json` -> `{"answer", "references": [{"number", "source_id", "text"}], "next_steps", "warnings"}` |
| Make a NotebookLM product (**uses quota; quotes only unless `--max-quota PERCENT`**) | `aistudio notebooklm make audio\|video\|slide-deck\|infographic\|comic\|site\|report\|interactive-report\|quiz\|flashcards\|mind-map <notebook> ["<focus>"] [--language vi] [--max-quota N -o <file or folder>] --json` |
| Save finished NotebookLM products (free) | `aistudio notebooklm product download <notebook> <product>\|--all [-o PATH] [--format F] --json` |
| Create a NotebookLM notebook, add sources, find new ones | `aistudio notebooklm create "<title>"`, `source add <notebook> <url or file>... \| --text T --title T \| --drive LINK`, `research start <notebook> "<question>" [--import]` |
| Song with Google Flow Music (flowmusic.app; **5 Flow Music credits, no quote from Flow Music**; writes .m4a, or .wav with `--wav`) | `aistudio flow music --prompt-file <file> [--lyrics-file <file>] [--length SECONDS] [--bpm N] [--seed N] [--title T] [-m 'Lyria 3.5'\|'Lyria 3 Pro'] --max-credits 5 -o song.m4a --json`; without `--max-credits` it only reports the price. No lyrics means an instrumental |
| Flow Music library (free; minimized Chrome): your songs with id, title, created, seconds, status (`done`, `in_progress`, `failed`) and `has_lyrics` | `aistudio flow music list [--search T] --json` |
| One Flow Music song's prompt and lyrics (free) | `aistudio flow music get <song-id> --json` |
| Download a Flow Music song that already exists (free; never overwrites without `--force`; .m4a, or .wav with `--wav`) | `aistudio flow music download <song-id> [-o song.m4a] [--wav] [--force] --json` |
| Flow video quote, or a 0-credit Flow image (`nano-banana-3`, `nano-banana-2.1`; `nano-banana-pro` is retired on `flow image`, and `nano-banana-2-lite` is not usable there because Flow saves 2.1 instead) | `aistudio flow video\|image --prompt-file <file> [-m MODEL] [--aspect A] [--count N] [--duration S] [--resolution 1k\|2k (image) or 360p\|720p (video, Omni 1.2 Flash)] [--thinking low\|medium\|high] [--upscale 2k] --json` |
| Flow video / image, paid or 4k/8k-upscaled (spends Flow credits) | the same command plus `[--upscale 4k\|8k] --max-credits <budget>` and `-o <path>` |
| Many Flow images from a file of prompts (**0-credit models make every one in one run**) | `aistudio flow image --prompts-file <prompts.jsonl> -o <existing folder> [-m MODEL] [--aspect A] [--count N] [--resolution 1k\|2k] [--thinking low\|medium\|high] [--upscale 2k\|4k\|8k] [--character X] [--ingredient <media id>] [--max-credits <budget>] [--start-at N] --json`; see "Flow image batches" below |
| Flow projects and media ids (free) | `aistudio flow projects --json`, `aistudio flow media [--project P] [--type video\|image\|audio] --json` |
| New Flow project (free; always a new one) | `aistudio flow project create '<Title>' --json` -> `{"id", "title", "url"}`: the new project's id, then pass it as `--project <id>` |
| Download Flow media (free, including `--upscale 2k`; `--upscale 4k\|8k` needs `--max-credits`) | `aistudio flow download <media-id> [--upscale 2k \| --upscale 4k\|8k --max-credits <budget>] -o <path> --json` |
| Edit, recolor, remove or extract named objects in a Flow image (Flow's image editor; `--list` is free, edits and extract measured 0 credits on Nano Banana 3, `--max-credits` required if Flow quotes > 0) | `aistudio flow image-edit <image-media-id> --list --json` to see detected segment names first, then `aistudio flow image-edit <image-media-id> [--remove '<Name>']... [--edit '<Name>=<instruction>']... [--color '<Name>=#RRGGBB']... [-o out.jpg] [--overwrite] [--max-credits N] --json` (combined into one Apply, ~1-1.5 min; Flow returns a JPEG; works on any version of an edited image), or `--extract '<Name>' [--background-only] [-o cutout.png] --json` (an RGBA PNG cut-out of that object, ~1 min; exclusive with remove/edit/color) |
| Frames (video) and reference images (video or image) | `--start-frame X`, `--end-frame X` (video only), `--ingredient X` (repeatable); X is a media id from `flow media`, or a local image plus `--i-have-rights` |
| Flow character from a description (Nano Banana 2.1: 0 credits) | `aistudio flow character create '<Name>' '<description>' -o robot.png --json` |
| Flow character from a photo (free; nothing is generated) | `aistudio flow character create '<Name>' --photo <image media id> --json` (a local file also needs `--i-have-rights`) |
| Flow characters: list, rename, personality (free) | `aistudio flow character list --json`, `aistudio flow character rename <id> '<Name>' --json`, `aistudio flow character personality <id> '<notes>' --json` (or `--personality` on create) |
| Feature characters in a Flow video / image | `--character '<Name or id>'` (repeatable) on `flow video\|image`; the quote rules below still apply |
| Flow scenes: list, join clips, download a scene (free) | `aistudio flow scene list --json`, `aistudio flow scene stitch <id> <id>@START-END -o out.mp4 --json`, `aistudio flow scene download <scene-id> -o out.mp4 --json` |
| Save a frame of a Flow clip as an image (free; for shot-to-shot chaining) | `aistudio flow frame save <clip media id> [--at SECONDS] [-o frame.jpg] --json`: the last frame by default, or the nearest frame to `--at`; pass the returned `media_id` to `--start-frame`, `--end-frame` or `--ingredient` (no upload, no `--i-have-rights`) |
| A whole Flow scene from one YAML file (see "Making a Flow scene"): plan and quotes are free, `--keyframes` also makes the free keyframes, `--max-credits` makes the clips | `aistudio flow storyboard scene.yaml --json` (plan + one total quote, nothing generated), then `--keyframes` (review the images in `scene.assets/`), then `aistudio flow storyboard scene.yaml --max-credits <total quote> -o scene.mp4 --json` |
| Character portrait model / full body (0 credits measured) | `aistudio flow character create '<Name>' '<description>' -m nano-banana-pro\|nano-banana-2-lite --json`, `aistudio flow character body <id> '<prompt>' -o body.png --json`, or a project image as the body (free): `aistudio flow character body <id> --media <media_id> --json`. Either is `done` only once Flow lists it as the character's body |
| Character voices: list, set, remove (free) | `aistudio flow character voices [--search TEXT] --json` (Flow's 30 presets and the project's custom voices), `aistudio flow character voice <id> <preset or custom voice name or media id> --json`, `aistudio flow character voice <id> --clear --json`; `flow character list` shows each character's `voice` |
| New custom voice for a character (0 credits measured) | `aistudio flow character voice <id> <preset> --style '<performance style>' [--voice-name '<Name>'] --json`: Flow saves a sample of the preset spoken in that style as a project voice, then gives it to the character |
| Edit a Flow clip (Omni 1.2 Flash, 8-second Veo 3.1 Lite clips: **24 credits, no quote from Flow**) | `aistudio flow edit <media-id> '<instruction>' --max-credits 24 -o out.mp4 --json` |
| Extend a Flow video (Omni Extend: 3 credits a second, 3 to 10 s; quote shown by Flow's own box) | `aistudio flow extend <media-id> '<what happens next>' --duration 4 --json` (quote only), then the same with `--max-credits <quote> -o next.mp4` |
| Flow Tools: list, read, save the code (free) | `aistudio flow tool list [--kind mine\|template\|community] [--search TEXT] --json`, `aistudio flow tool get <id> --json`, `aistudio flow tool export <id> <empty folder> --json` |
| Build or change a Flow Tool (no credits; a daily limit on builds) | `aistudio flow tool create --prompt-file <file> --json`, `aistudio flow tool edit <id> --prompt-file <file> --json` |
| Use a Flow Tool: list its controls, then run steps and save what it downloads (free unless its code calls `Flow.generate`) | `aistudio flow tool use <id> --json` lists `controls` (n, kind, label, value, min/max); `aistudio flow tool use <id> '<N or label>=<value>' '<N or label>' … -o <folder> --json` runs them in order: `=VALUE` sets a box, slider, checkbox or file upload (a local path), no value presses a button, `'@<label>'` waits until that control is there and enabled, `'?<text>'` waits until the tool's screen shows the text (each up to `--step-timeout` seconds). The result has `steps`, `files` (saved downloads) and `text` (the tool's screen) |
| Split an image into depth layers (Flow's Image Extract; measured 0 credits) | `aistudio flow layers <image.png or Flow media id> -o <empty folder> --json`: one `NN-name.png` per layer; the result lists `layers` (name, index, width, height, path) and `credits_spent` |
| Make a transparent PNG sticker (Flow's Sticker Maker; measured 0 credits) | `aistudio flow sticker '<subject>' -o sticker.png [--style none\|die-cut\|risograph\|woven-patch\|polymer-clay\|emblem] --json`; Flow also keeps it in the project (`media_id`) |
| Make an editable SVG scene (Flow's SVG Editor; measured 0 credits) | `aistudio flow svg '<prompt>' -o <empty folder> --json`: `scene.svg` (image plates and live text) plus the PNGs it saves to the gallery (`saved`). The editor first reloads every scene saved in that project; after a few runs a remote browser tab can run out of memory ("could not read the tool's screen"). Then make a new project (`aistudio flow project create <title>`, free) and pass `--project <id>`; don't retry in the same project |

- `models list --json` gives each model `starred`: `true`/`false`, or `null` when the stars could
  not be read. Say "unknown", not "not starred".
- An AI Studio tab open at the same time can overwrite a star change.
- Speech: expression tags such as `<laugh>` go inside the text.
- `--image` and `transcribe` upload the file to the user's Google Drive (AI Studio's folder):
  say so when the file is private. `--vocabulary` turns timestamps and speaker labels off
  (AI Studio cannot combine them); pass brand or person names there, or they may be dropped.
  Without it, AI Studio's defaults return `segments` with word times and speakers (`gemini-transcribe-1`
  leaves speakers off: add `--diarize`) (the `-o`
  file has one timed line per sentence). A long
  recording may need `--timeout`; a transcript cut off at the output limit comes with a warning.
  Audio may be .mp3, .wav, .m4a, .flac, .ogg/.opus, .aac or .aiff, or audio-only .mp4/.webm up
  to 50 MB (for larger ones or video files, ask the user to convert to .m4a/.mp3). A warning that AI Studio "replied with plain text, not a transcript" means it may
  have refused: show the user the text, do not present it as a transcript.
- Generation spends the user's quota or money: run one request per user ask and never retry in a
  loop. An existing output file is never overwritten without `--force`, which needs the user's OK.
- **Flow images and 0-credit chat asks.** Image models on `flow image` are `nano-banana-3` and
  `nano-banana-2.1` (`nano-banana-pro` was retired for `flow image` in Dec 2026: use
  `-m nano-banana-3`; `nano-banana-2-lite` is not usable in `flow image` because Flow lists it as
  an image default but saves Nano Banana 2.1 instead; `flow character create` keeps its own model
  picker). With `nano-banana-3`, asking for a transparent background in the prompt returns an RGBA
  PNG with transparent pixels. Image options: 14 `--aspect` ratios (`8:1`, `4:1`, `21:9`, `16:9`,
  `3:2`, `4:3`, `5:4`, `1:8`, `1:4`, `9:16`, `2:3`, `3:4`, `4:5`, `1:1`), `--resolution 1k|2k`
  (`nano-banana-3` only), `--thinking low|medium|high` (`nano-banana-2.1` and `nano-banana-3`),
  and `--upscale 2k|4k|8k` (also on `flow download`: `2k` is free as of 2026-12-12 and needs no
  `--max-credits`; `4k` and `8k` have unmeasured prices so they require `--max-credits > 0` — ask
  the user first — and for `nano-banana-3` images Flow gates `4k` and `8k` behind a higher Google
  plan, showing "Upgrade"). As of 2026-12-12 both image models cost 0 credits: Flow either
  generates without asking or asks in chat with no Approve card ("Generating 2 images will cost 0
  credits (Free). Do you want to proceed?"), so `flow image` without `--max-credits` already makes
  and downloads 0-credit images (`"status": "done"`, `credits_spent` 0). Run it only when the user
  wants the images. aistudio types the chat answer
  itself: for 0 credits it says yes when the question plans the requested count, model and
  aspect (a warning says "aistudio said yes"); for a price it returns `"status": "quoted"`
  without `--max-credits`, or says yes when the price fits `--max-credits` and the plan matches,
  exactly like a card (`"quote_source": "chat"`). Otherwise
  it types no and stops: `AGENT_REPLY` (free plan mismatch), `OVER_BUDGET` (re-run with the
  `--max-credits` its hint names, if the user accepts that price) or `PLAN_MISMATCH`; the
  `message` quotes Flow's question and nothing was generated or spent. Never answer Flow's chat
  yourself in the browser.
  A `TIMEOUT` error saying Flow "was still generating without asking"
  or "had not finished replying" means Flow may still finish the images: tell the user to check
  the project in Flow, never re-run it blindly: find the newest images with `flow media` and
  `flow download` them. A warning that Flow's reply "never reached aistudio" means the image was
  found in the project instead (its model and attachments were not checked: look at it). Video
  models quote first (verified).
- **Flow image batches (`flow image --prompts-file`).** The file is JSON Lines: one prompt per
  line, as a JSON string or `{"prompt": "..."}`; write a prompt's own line breaks as `\n` (a
  plain multi-line text file is not a batch file). `-o` must be an existing folder; files are
  `<number>-<words of the prompt>-<n>.jpg`, the number being the prompt's place in the file.
  **With 0-credit models (`nano-banana-3`, `nano-banana-2.1` as of 2026-12-12) the whole batch
  generates in one run: before running it, tell the user how many prompts it holds (each makes
  `--count` images) and get their OK.** A big batch can also hit Flow's "unusual activity" limit
  (`RATE_LIMITED`): do not loop, wait several minutes. When Flow quotes a price, the batch first
  quotes every prompt (nothing spent without `--max-credits`), `"status": "quoted"` with
  `quote_credits` as the total, and `--max-credits` is then the budget for the whole batch (over
  it: `OVER_BUDGET`, nothing approved). Ask the user, then re-run with
  `--max-credits <quote_credits>`. With `--upscale 4k` or `8k`, `--max-credits > 0` is required up
  front and shared across the batch (`--upscale 2k` is free). `--resolution`, `--thinking` and
  `--upscale` apply to every prompt;
  `--ingredient` must be media ids (a local file would be uploaded once per prompt). The prompts
  run one at a time and the first
  error stops the batch; nothing is retried. The result has `results[]`, one per prompt, with
  `index`, `status` (`done`, `quoted`, `failed`, `timeout`, `not_run`), `media_ids`, `files`,
  `credits_spent` and, for the failure, `error`, plus `resume_at`. Report to the user which
  prompts finished; check the Flow project (`flow media`) before continuing, because the
  prompt that failed may have been made; then, with the user's OK, re-run the same command
  plus `--start-at <resume_at>`. Never re-run the whole file with `--force`: finished prompts
  would be generated again (without `--force` the run is refused up front, because the files of
  the finished prompts exist).
- **Flow: never pass `--max-credits` unless the user gave a budget for this request.**
  1. Run without it first. The result has `"status": "quoted"`, `credits` and `plan`, and Flow's
     request is declined (nothing waits in Flow). If `"declined": false`, Flow's request is still
     waiting: tell the user to press Reject on it in Flow, never Approve.
  2. Show the user the cost and ask.
  3. Re-run with `--max-credits <credits>`.

  `flow music` works the same way, but its price (5 credits) is aistudio's measured one: Flow
  Music shows no quote. A `GENERATION_FAILED` or `TIMEOUT` names the job; run
  `aistudio flow music list --json` (free) before any re-run: a song that did finish shows
  `done`, and `flow music download <song-id>` saves it. `flow music list`, `get` and `download`
  never spend and need no `--max-credits`. A prompt that is exactly `list`, `get` or
  `download` needs `flow music generate` in front.

  For `flow video`/`flow image`, `OVER_BUDGET` and `PLAN_MISMATCH` mean Flow's offer was rejected
  and nothing was spent. For `flow edit`, `flow character create` and `flow character body`, `OVER_BUDGET` is
  aistudio's own refusal before anything was sent; so is it for `flow extend`, against Flow's
  quote.
  A quote-only run with a local file (`--i-have-rights`) still uploads the file. Pass the reported
  `uploads[].media_id` in the paid run, because the same file name cannot be uploaded twice.
  `"quote_source": "page"` (with a warning) means Flow's chat reply could not be read (its chat
  moved to a WebChannel on 2026-11-11), so the price was read from its permission card; the same
  checks, including the attached ingredients, and the `--max-credits` limit applied, and only
  Approve is ever pressed (never "Always approve in project"). Treat the quote as usual.
  `"status": "timeout"` means the job was approved: give the user `project_url`. Its
  `credits_spent` is measured (`credits_left` too); 0 with a warning means Flow has not charged:
  the job failed (Flow shows "Failed" when busy) or is still queued, so check Flow before a
  re-run. An `AGENT_REPLY` saying Flow's reply "never reached aistudio" spent nothing (the
  request was rejected): re-running is safe.
  `GENERATION_FAILED` means Flow started the job and then failed it, for example its filter for
  real or famous people; the hint says what was charged (failed jobs were refunded). Re-running
  the same prompt and images usually fails again: change the shot (wider, another keyframe)
  and ask the user before spending again. In a character run, dropping `--character` and keeping
  a keyframe that shows the character as `--ingredient` got past this filter once.
  `RATE_LIMITED` ("unusual activity", or "too many generations are running") is Flow being busy,
  not the prompt: nothing was spent; wait a few minutes (other sessions may be generating too),
  then try once more. Never retry in a loop.
  After a `--max-credits` run, any other error may mean credits were spent (the hint says so and
  names the media): never re-run it without the user's OK.
  A `VALIDATION_ERROR` saying Flow generates without asking means Flow's "Confirm before
  generating" is set to Never. Tell the user; aistudio will not change it.
- **After any error from a paid command, check the spend log before a re-run.** Run
  `aistudio spend --since 1h --json` (add `--command flow` to narrow it). Every run that spent or
  may have spent is logged there, including failures and timeouts: a `"failed"` entry has
  `credits_spent: null` (unknown) and `max_credits`, the most it could have cost; a `"timeout"`
  entry names the job (`media_ids`, `job_id`, `url`). If the log shows an entry for the run, treat
  the run as possibly paid: look at the named media or job in Flow first and ask the user before
  spending again. No entry means nothing was sent (a refusal such as `OVER_BUDGET`, or a quote),
  so a re-run is safe. The log holds no prompt text or error messages: those are in the error
  output. If `aistudio spend` cannot read the log, treat the run as possibly paid.
- **Never pass `--i-have-rights`** unless the user confirmed they have the rights to that exact
  file. It answers Flow's "Rights to use this image" question for them, and AI Studio's upload
  notice ("Start creating with media", Acknowledge) for `transcribe` and `generate image
  --image`. When `transcribe` or `--image` fails with "AI Studio asks you to confirm you have the
  rights", nothing was generated: ask the user, then re-run with `--i-have-rights` or let them
  answer it once themselves with `--visible`.
- Flow character names are unique per project (Flow attaches characters by name). If
  `--character` says several characters share a name, show the user `flow character list` and ask
  which one to rename; never pick one yourself. A `PLAN_MISMATCH` about characters or media means
  Flow's request carried other attachments than asked (e.g. a leftover in Flow's prompt box): it
  was rejected and nothing was spent. Tell the user to check the prompt box in Flow before a
  re-run. A character's image id is not an ingredient: use `--character` instead.
- Character voices: `--style` saves a new custom voice in the project each time it runs, so run
  it once per user ask. After an error that mentions a saved voice, never re-run with `--style`:
  give the character that voice by its media id (the hint names it). Custom voice names are
  unique per project; a clash is refused before anything is saved.
- After `flow extend`, `flow scene download <scene_id>` gives the source and the extension joined.
  `scene_id` can be null when Flow had not listed the scene yet: find it with `flow scene list`.
  To make it longer, run `flow extend` again on the newest clip (the scene's last clip); each
  extension adds the length you asked for (`--duration 3..10`; the old Veo Extend added 7–8 s).
  Only the last clip of a scene can be extended.
- Stitch trims are whole seconds (`<id>@2-5`).
- `flow edit` costs 24 credits with no quote: ask the user before passing `--max-credits 24`.
  Only 8-second Veo 3.1 Lite clips have a measured price; others are refused.
- Since 2026-11-11 Flow's Extend is Omni Extend (Omni 1.2 Flash, from the "+" on a clip's tail,
  for Omni and Veo clips alike). Its box shows "Generating will use N credits" before Start; `flow
  extend` reads that number (`"quote_source": "page"`). Without `--max-credits` it sends nothing
  and returns `status: quoted` with `credits` and `seconds`; with it, a quote above the budget
  is `OVER_BUDGET` before anything is sent. Ask the user before passing `--max-credits`. If a
  clip still offers the old "Extend (Veo 3.1 - Lite)", it is charged without a quote and priced
  from the measured table (10 credits).
- `flow character create` is charged without a quote. aistudio checks its own measured price
  table. Ask the user before passing `--max-credits`, and relay any warning that Flow charged a
  different amount. "no measured price" is final: do not retry with a higher `--max-credits`.
- `flow music list` has no `model` yet (`null`: Flow Music's song records do not name it).
- Image and music results: `files[]` holds `path`, `mime_type` and `bytes`. Music `text` is the
  lyrics, or `<instrumental>`. Relay any `warnings` (e.g. the file's extension does not match its
  type).
- **Flow Tools.** Flow copies a template when its code is read, so `flow tool get|export` refuses a
  template unless `--allow-remix` is passed, which leaves "Remix of X" in the user's tools: ask first.
  `flow tool create` and `flow tool edit` cost no credits, but each try counts toward a daily limit
  and Flow does not say how many are left: run one per user ask, no loops. A `"status": "timeout"`
  (exit 2) means the agent may still be working: give the user `url`, never re-run. `"may_spend_credits":
  true` means the Tool's code calls `Flow.generate.*`, and Flow gives no quote when a Tool runs: tell
  the user before they use it. Only the user's own Tools can be edited.
- **When to build a Flow Tool.** Build one only when the job needs Flow itself: Flow's AI
  (`Flow.generate` for images, video or text; spends credits), media in the user's Flow project, or
  a page other people will use inside Flow. Keep exact logic, batch scripts, outside APIs and heavy
  compute in normal code: the Tool's code is written by Flow's agent with no tests, every fix uses a
  daily build, and its sandbox blocks most outside servers. Check `flow tool list --kind template`
  first. In the `create` description ask for real HTML controls with visible text labels, every
  export through `Flow.download`, and "no Flow.generate" when no AI is needed, so `flow tool use`
  can drive it for free. For slow AI steps ask for a ready signal the CLI can wait on: a button
  that is disabled while the step runs, or a progress text such as "4 / 4 ready". Spell out exact
  rules and numbers rather than goals. After `create` or `edit`, run `flow tool use <id>` with no
  steps: "the Tool did not start" means the new code crashes (tell the user; one `edit` that
  names the error usually fixes it). For a Tool that calls `Flow.generate`, listing is refused
  without `--allow-spend` too, because a Tool could generate as soon as it opens: check the code
  (`flow tool export`) that `Flow.generate` runs only from a button, tell the user, then list with
  `--allow-spend`; `credits_spent` should be 0. An edit can end with the agent saying it is done
  but nothing saved (`SERVER_ERROR` "saved nothing"; `version_id` unchanged in `flow tool get`):
  tell the user before trying again.
- **Using a Flow Tool.** List the controls first and use the labels or numbers it prints. A label
  that matches several controls is refused (use the number). Numbers can change after a step adds
  controls (an upload often does), so prefer labels in a long step list.
  - A step returns once the tool's screen stops changing, which can be long before slow AI work
    ends (a screen can sit on "Rendering video..." for minutes). After each slow step add a wait
    step: `'@<next button>'` or `'?<progress text>'`, with `--step-timeout 600` or more for images
    and video. A wait that runs out fails with the end of the tool's screen in the hint; the
    work may still finish in Flow, so check `flow media` before running the step again.
  - For a tool with no upload box that takes a file by drag and drop, pass `--drop <file>`
    (dropped before the steps). Uploads send the file to Flow's tool page: say so when the file is
    private.
  - What the tool saves into the Flow project (`Flow.save`) is downloaded into `-o` too and listed
    in `saved_to_flow` (media id, path); it also stays in the project. Images and videos it
    generates also appear in `flow media`, so `flow download` can fetch them later.
  - A tool whose code calls `Flow.generate.*` is refused without `--allow-spend`: Flow gives no
    quote for a Tool, so ask the user first; the result then has `credits_spent`. A template needs
    `--allow-remix` (ask first: opening it adds a remix). Saved files never overwrite without
    `--force`; a clash gets `-2` in its name.
  - **Nano Banana 3 template tools (measured 0 credits, 2026-12-12).** Prefer the dedicated
    commands: `flow layers` (Image Extract), `flow sticker` (Sticker Maker) and `flow svg` (SVG
    Editor). They check the saved Flow API calls before reusing a single named remix. If the
    check fails or the match is ambiguous, ask before passing `--allow-remix`. Opening Google's
    template may add a copy. Check `remix_created` and `credits_spent` in the result. A credit
    drop also appears in the error hint and `aistudio spend` if the command fails.
    `flow layers` accepts PNG, JPEG, WebP or a Flow image media ID. Avoid concurrent saves in
    the project during sticker and SVG exports. If gallery images are missing at `--timeout`,
    check the reported counts and saved `scene.svg` before retrying. With
    `flow tool use`, their code calls `Flow.generate.imageLayers` / `svgLayers`, so each needs
    `--allow-remix --allow-spend` (ask the user first). Ids from `flow tool list --kind template`;
    these recipes worked live:
    - Sticker Maker (transparent PNG sticker; opens behind a quickstart dialog, press
      "Write a Prompt" first): `flow tool use <id> --allow-remix --allow-spend --step-timeout 240
      -o <dir> 'Write a Prompt' '3=<subject>' 'Die-cut vinyl' Generate '@Export' Export --json`
      (styles: No style, Die-cut vinyl, Risograph, Woven patch, Polymer clay, Emblem). The sticker
      arrives in `saved_to_flow` as an RGBA PNG.
    - SVG Editor (an image split into editable layers): `flow tool use <id> --allow-remix
      --allow-spend --step-timeout 240 -o <dir> 1 'Create a new image=<prompt>' Create
      'Save to gallery' --json`. "Create from prompt" matches 2 controls, so press `1`. Saves
      one layered image when supported. The flat fallback saves one RGBA PNG per object layer,
      the background plate and the composite. Text appears only in the composite PNG.
    - Image Extract (layers of an existing image, edit or upscale one layer, export it as PNG):
      first run `flow tool use <id> --allow-remix --allow-spend` to see the controls (a fresh
      remix shows "Select from Flow" / "Upload file" / "Try sample"). Then e.g.
      `'Prompt to edit=<change>' 'Apply prompt edit' '?<text shown when done>' 'Export layer PNG'`.
      "Apply prompt edit", "Upscale and enhance" and "Split" are slow: add a wait step before
      exporting, or the export has the layer before the change.
    - Form Fill (3D text or an image moulded into a shape, in a material; measured 0 credits,
      ~105 s): `flow tool use <id> --allow-remix --allow-spend --step-timeout 400 -o <dir>
      'Text Input=<TEXT>' '<material>' '<aspect>' Generate '?Render complete' --json`. Shapes:
      Circle, Pill, Rectangle, Square, Triangle, Tomato (or Upload your own); materials:
      Inflatable Vinyl, Sculpted Clay, Translucent Jelly, Liquid Chrome, Matte Architectural Foam,
      Custom Material (then `'Custom Material Prompt=<text>'`); aspects 1:1, 3:4, 4:3, 16:9, 9:16.
      The render (PNG) lands in the project and in `-o`.
    - Parallax Poster (a poster split into depth layers; measured 0 credits, ~3 min):
      `flow tool use <id> --allow-remix --allow-spend --step-timeout 500 -o <dir> 'Generate ✦'
      'Describe it=<poster brief>' '2:3' Generate '@Use poster' 'Use poster' --json` saves the
      poster and its layer PNGs to the project. The tool reopens on its last poster (then
      'Generate ✦' is missing: list the controls first). Its video export ("Export", "Video",
      "Render") needs WebGL, which the ShardX browser lacks ("Error creating WebGL context"); try
      it only with a local `--visible` browser.
    - Image Brush, Collage and Blueprint Editor are drawing, arranging and room-planning editors
      driven by the mouse; no one-command recipe. Use them in Flow, or list their controls with
      `flow tool use <id> --allow-remix --allow-spend` for single steps.
    - Others in the set (Parallax Poster, Blueprint Editor, Image Brush, Collage, Form Fill) are
      not measured: list their controls first and check `credits_spent` afterwards.
  - For transparent PNGs without a tool, `flow image -m nano-banana-3` with "on a fully
    transparent background" in the prompt returns RGBA (measured). For one object removed, recoloured
    or cut out of an existing image, Flow's image editor does it (0 credits measured) but aistudio
    has no command for it yet: tell the user to use the image page in Flow.
  - Video made inside a Tool: a last frame passed to `Flow.generate.video` may be ignored (the clip
    is then made from the first frame only), and clips joined in the browser by recording playback
    have no duration in the file. Join clips on the computer instead, and check the result.
- Browser commands (`app create/prompt`, `generate …`, `transcribe`, `voices list`, every `flow …`, every `gemini …`) share one
  Chrome
  profile: run them one at a time. A "profile is in use" error means another one is running;
  wait for it rather than retrying in a loop.
- **Gemini app (`aistudio gemini`).** Uses the profile's signed-in browser on `gemini.google.com`
  (no API key, no Flow credits; uses the account's Gemini app limits). Write user prompts to a file
  and pass `--prompt-file <file>`. `--model` matches case-insensitively by name or a unique
  prefix/substring (`auto`, `helium`, `neon`, `carbon`); models gated behind a higher Gemini plan
  (e.g. `4 Carbon` on a Pro account) fail with `VALIDATION_ERROR` before sending anything. If
  Gemini shows its first-run notice (`.interstitial-tos-container`, "Let's get started … Chats help
  train generative AI"), aistudio warns in `warnings` and **never presses "Get started"** — never
  accept Google's terms for the user; relay the warning so the user can open `gemini.google.com` in
  that profile and decide themselves.
- **NotebookLM (`aistudio notebooklm`).** Plain HTTP with the profile's saved sign-in: no browser,
  so it can run next to browser commands. `<notebook>`, `<source>` and `<product>` take an id, the
  start of an id, or an exact title (a notebook also its link). `aistudio notebooklm --help` lists
  every group: `source`, `note`, `label`, `collection`, `share`, `make`, `product`, `research`,
  plus `summary`, `suggest`, `configure`, `language`.
  - There are no credits: NotebookLM counts percent of a 5-hour and a weekly window. Run a `make`
    command without `--max-quota` first, tell the user the estimate, and pass `--max-quota` only
    after their OK. Audio is about 9%, a video 9%, a cinematic video 64%, slides 7%, a report 2%,
    an immersive audio 15%, a comic 2 to 10%, a site 2%, the rest about 1% or less; deep research 2%.
  - Every `make KIND` takes a prompt of the user's own (`["<focus>"]` or `--file F`), `-s <source>`
    (repeat), `--language CODE` and `--later` (NotebookLM runs it when there is room; it does not
    wait). Pick the options that fit the request. Each kind's own:
    - `audio`: `--format deep-dive|brief|critique|debate|immersive`, `--length short|default|long`;
      immersive takes `--minutes 5|10|20|30|40`, `--show`, `--voice` and `--soundscape`, not `--length`.
    - `video`: `--format explainer|brief|cinematic|short`, `--style auto|classic|whiteboard|heritage|
      paper-craft|watercolor|anime|retro-print|kawaii|custom` (custom needs `--style-prompt "<look>"`),
      `--review`. Cinematic and short take no style; cinematic takes no language.
    - `slide-deck`: `--format detailed|presenter`, `--length default|short`, `--review`,
      `--save-as pptx`.
    - `infographic`: `--orientation landscape|portrait|square`, `--detail concise|standard|detailed`,
      `--style auto|sketch-note|professional|bento-grid|editorial|instructional|bricks|clay|anime|
      kawaii|scientific`.
    - `comic`: `--style default|watercolor|kawaii|fantasy`, `--format landscape|portrait`,
      `--length one-page|medium|long`.
    - `report`: `--format briefing|study-guide|blog-post|custom` (custom follows only the prompt).
      `interactive-report`: `--format learning-overview|executive-overview`.
    - `quiz`, `flashcards`: `--quantity fewer|standard|more`, `--difficulty easy|medium|hard`,
      `--images/--no-images`; quiz also `--type fill-in-the-blank|multiple-choice|multiple-select|
      short-answer` (repeat).
    - `site`, `mind-map`: only the shared options.
  - `product download --format md` saves the words of a deck or comic, a quiz, cards or a mind map.
  - `configure <notebook> --prompt "<instructions>"` sets the chat's own instructions; also `--goal
    default|learning-guide|custom` and `--length default|longer|shorter`.
  - `make slide-deck|video --review` stops at a draft (status `pending_review`). `product get --json`
    gives it as `draft` (one text per page): show it to the user, then `product approve
    [--change "<what to do differently>"] --max-quota N` makes the product. The change is applied and
    the product made in one step, without a second draft; this is where the quota is used.
  - `product revise <notebook> <deck or comic> [--change PAGE TEXT] [--add PAGE TEXT] [--delete PAGE]
    [--order 3,1,2] --max-quota N` makes a changed copy (about 0.5% for each page drawn).
  - `suggest <notebook> --for audio|brief-audio|immersive-audio|video|quiz|flashcards --json` gives
    `ideas[]` with a `prompt` for `make` (about 0.08% of the quota). For an immersive audio each also has
    `show`, `voice` and `soundscape`: pass them as `--show`, `--voice` (repeat per speaker) and
    `--soundscape` of `make audio --format immersive`.
  - `make` waits until the product is ready (audio and video can take 10 to 30 minutes). After a
    timeout do not make it again: `product wait`, then `product download`.
  - Ask first before `delete`, `clear-chat`, `share public --on`, `share add` (gives other people
    access; `--notify` sends them an email) and `language CODE` (changes the whole account).
  - An account that never opened NotebookLM answers "not found": ask the user to open
    notebook.google.com once in that profile; never accept its terms for them.
- `app diff --json`: `files[]` has `path`, `status` (`added`, `removed`, `changed`), `binary`,
  `added`/`removed` line counts and the unified `diff` text; `summary` totals them. A turn is one
  builder prompt (turn 1 is the first, and shows every file as added); `prompt` is only the start of
  what was asked. With `--against` the folder is the "before" and `turn` is null. It reads only: the
  app and the folder are never changed. `--turn` and `--against` do not combine. The files of older
  Drive apps cannot be diffed.
- `app export` refuses a non-empty folder. Never retry with `--force` (which overwrites files)
  without the user's OK.

## Making a Flow scene (story, character and setting that stay the same)

**Shortcut: `aistudio flow storyboard <file.yaml>`** runs the whole recipe below from one file
(write the file with your file tool; `docs/examples/flow-storyboard.yaml` in the repo shows every
field). Keys: `project`, `style`, `wardrobe` (pasted unchanged after every prompt), `model`,
`duration`, `aspect`, `characters` (`name` only for an existing one, `id` to be exact, or
`create: {description | photo: <media id>, personality}`), `locations` (`prompt` for a free plate,
or `media`), and `shots` (`id`, `prompt`, `say`, `speaker`, `join: cut|frame|extend`, `mode:
start_frame|ingredient`, `characters`, `location`, `keyframe` (text, or `{prompt, characters,
location, ingredients, media}`), `frame_at`, `ingredients`, `model`, `duration`, `aspect`,
`trim: [start, end]`). The whole file is checked first and every problem is listed (a start frame
with a character, two ingredients with a character, an extend shot with anything but a prompt and a 3–10 s `duration`,
fractional trims, duplicate character names); relay them and fix the file, nothing ran.

1. Run it with no flags: spends nothing, makes nothing. The result has `status: "quoted"`,
   `shots[]` (steps, `quote`, `quote_basis`) and `quote.credits`, the total for the clips still to
   make. One Flow quote is asked per model, length and aspect (without attachments); extensions
   are 3 credits a second (`quote_basis: "table"`).
2. Optional: `--keyframes` also creates the characters, plates and keyframes (Nano Banana 2.1, 0
   credits, but they do generate in the project and count toward Flow's rate limit). Look at the
   images in `<file>.assets/`; to redo one, change its keyframe prompt and run `--keyframes`
   again (finished and unchanged assets are reused).
3. Show the user the total and ask. Then `--max-credits <total> -o scene.mp4`. It is refused
   before anything is made when the quotes exceed the budget; each clip is capped at its own
   quote; the run stops at the first error and never retries a paid step.
4. A failed run returns `status: "failed"` (or `"timeout"`, exit 2) with `error` and `shots[]`
   saying which shots finished. State is kept in `<file>.state.json`: running the same command
   again continues after the finished shots and never pays for them twice. Editing a finished
   shot is refused. A shot whose status is `unknown` or `timeout` may have been charged: it is
   blocked until the user has looked in Flow; then pass `--adopt <shot>=<clip media id>` (from
   `flow media --type video`). Ask the user before every re-run that can spend.

Limits: no local image is uploaded from a storyboard (use media ids; `--i-have-rights` is never
passed); new characters get no voice (`flow character voice` first); a start-frame clip takes no
extra ingredients (not measured); an extension is Omni Extend (Omni 1.2 Flash): it adds its `duration` (3–10 s,
default 4) at 3 credits a second and takes no frames or characters; a clip's quote is checked again when it is made and a higher one is refused.
The manual steps below are what it does.

A **clip** is one generation (3–15 s on Omni 1.2 Flash; 4, 6 or 8 s on Veo 3.1 Lite). A **scene** is Flow's timeline of
clips: `flow extend` adds a clip to the same scene, and `flow scene stitch` joins clips into a new
one. Flow keeps nothing between generations except what you attach, so consistency comes from
fixed inputs, not from Flow remembering.

1. **Story bible (free).** Before any video, write down and reuse word for word:
   - the character: a Flow character (`flow character create`, then `body` and `voice`), attached
     with `--character '<Name>'` on every image and clip;
   - the setting: one or two free **location plates** (`flow image`, no people, same aspect as the
     video), passed as `--ingredient <plate id>` on every shot in that place;
   - fixed sentences for wardrobe, setting and style (light, lens, colour, aspect). Paste them
     unchanged into every prompt; a changed adjective gives a different gym or outfit;
   - product or brand images (app screens, logos) as `--ingredient` ids from `flow media`.
2. **Storyboard.** One line per shot: framing, action, spoken line (under about 20 words for an
   8-second clip), and how it joins the next shot (extend, cut, or a saved frame).
3. **Keyframes (free).** Make each shot's first frame with `flow image --character …
   --ingredient <plate> [--ingredient <product>]`, review them together, and redo only the weak
   ones. Check face, outfit, setting and props against the bible before any credits are spent.
4. **Clips (credits).** Flow cannot combine a start frame with a character (its agent replies
   with a question, `AGENT_REPLY`, nothing spent). Pick one per clip:
   - `flow video --start-frame <keyframe id>`: the clip opens on the exact keyframe, but the
     character (and its saved voice) is not attached;
   - `flow video --ingredient <keyframe id> --character '<Name>'`: the character's look and
     voice, with the keyframe only as a guide.

   With a character, pass at most one `--ingredient`: a character plus two failed with
   `INVALID_ARGUMENT` (refunded). Flow's filter for real or famous people can block realistic
   face-to-camera shots of a made-up character (`GENERATION_FAILED`, refunded); a wider shot,
   or the face out of frame with the line spoken off-screen, got through.

   Quote first and ask (the rules above). Draft on Veo 3.1 Lite (10 credits a clip, measured for
   both); Omni 1.2 Flash is 3 credits a second at 720p (6 a second past 10 s, up to
   15 s) and about a third of that with `--resolution 360p`.
   - Same shot continuing: `flow extend <last clip> '<prompt>' --duration 4` (quote first: 3
     credits a second; ask before passing `--max-credits`).
   - New angle in the same moment: `flow frame save <clip>` and pass the frame as
     `--start-frame` or `--ingredient` of the next clip.
   - Hard cut: a new keyframe from step 3.
5. **Assemble (free).** `flow scene stitch <id>@START-END …` (whole seconds) and
   `flow scene download`.

Prompt tips: say who speaks and put the line in quotes (`She says: "…"`); keep one action per
clip; describe camera and light the same way every time; name the brand on screen only when a
brand image is attached (models misspell text). Check each result for a changed face, outfit,
setting or prop before the next step, and fix the keyframe rather than paying to re-roll a clip.

## Not available yet

These are not in the CLI yet. Say so plainly; do not drive the browser or call Google's internal
endpoints yourself.

- Video in AI Studio (Veo asks for a paid upgrade): use `aistudio flow video` (Flow credits).
- Imagen: AI Studio's Imagen page refuses this kind of session. Use a Gemini image model.
- Chatting through a Gemini API key: not supported; use `aistudio gemini chat` to chat with the Gemini app (gemini.google.com).

## Build or change an app (only when the user asks)

```bash
aistudio app create "<idea>" --json             # new app
aistudio app prompt <app-id-or-prefix> "<change>" --json
```

- Both take a few minutes, use the user's Build quota, and open a minimized Chrome window.
  Run them in the background if your harness supports that.
- Result: `{app_id, url, title, status, files, seconds}`. Read `status` from the JSON, not the
  exit code. `"timeout"` means aistudio stopped waiting before the builder finished: give the user
  the `url` to check.
- Pass the user's own words as the idea/change; do not expand them.

## Ask first

Get the user's explicit OK before:
- `aistudio auth logout` and `aistudio profile delete`, which delete credentials;
- any `aistudio dev …` command, which opens a browser and records traffic.
- `--force` on `aistudio app export`, which overwrites files in the target folder.
- `aistudio notebooklm … --max-quota`, which uses NotebookLM quota (say the estimated percent), and
  the NotebookLM commands that delete or share.

- `aistudio colab --allow-spend new|run ...`, which starts a Colab VM that uses compute units
  (say which GPU or TPU, if any).

`--profile NAME` selects another signed-in Google account (`aistudio profile list --json`).
A profile can drive a ShardX browser profile instead of its own Chrome (`aistudio profile browser`
shows which); browser commands then run in that ShardX profile and never stop it. Do not change
it (`profile browser SPEC`, `login --browser shardx:…`) unless the user asks: changing it forgets
the profile's saved sign-in, so the user must run `aistudio -p NAME login` again.

## Google Colab (`aistudio colab`)

`aistudio [-p PROFILE] colab [--account NAME] [--allow-spend] <colab args...>` runs Google's Colab
CLI (google-colab-cli) as one Google account: the profile's name, or `--account NAME`. Each
account has its own sign-in and session list. Everything after `colab` goes to the Colab CLI
(`usage`, `sessions`, `status`, `exec`, `upload`, `download`, `ls`, `stop`, ...;
`aistudio colab help` lists them). `new` and `run` start a VM and are refused without
`--allow-spend`: ask the user first. The first command for an account opens a browser sign-in.
`aistudio colab accounts [--json]` lists every Colab account (the profiles plus any account with a
session list), whether it is signed in, and its saved session count; it starts no sign-in.
`aistudio usage [--no-flow] [--no-colab] [--json]` reads Flow credits (opening each logged-in
profile's browser one after another) and Colab compute units (only for signed-in Colab accounts;
never opens a Colab sign-in) into one summary.
