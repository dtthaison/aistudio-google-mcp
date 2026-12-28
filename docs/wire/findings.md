# M1 discovery findings

- Date: 2026-10-06
- Code at capture time: `107829f` (capture), `ca4f037` (final redactor)
- Fixtures: `tests/fixtures/` (92 files, 39 methods, 1.6 MB), redacted and leak-checked twice
- Account: one consumer Google account, `authuser=0`

## What was exercised

The user's capture session exercised:

- page load;
- Build mode (applet creation);
- token counting;
- **image generation** (`gemini-3.1-flash-lite-image`);
- **TTS** (`gemini-3.8-flash-tts`, voice "Fola");
- saving that chat as a prompt (`CreatePrompt`).

The session did **not** exercise:

- a plain Gemini text chat (with or without Search, code execution or thinking);
- Gemma;
- prompt rename or delete;
- the model picker chips, or starring a model;
- image editing or transcription;
- video or music generation.

## Hypotheses (spec §12)

| # | Hypothesis | Result | Evidence |
|---|---|---|---|
| H1 | X-Goog-Api-Key is a static web key | **true** | `aistudio login` captured it from the `x-goog-api-key` header of live MakerSuite requests (`api_key_captured: true`). 54 replays signed with it returned 200. |
| H2 | Prompt-library RPCs do not need BotGuard | **likely true** | **Reads:** `ListPrompts` replayed over plain HTTP returned `http-ok` 4/4. **Writes:** `CreatePrompt` replayed returned `http-reached`, a 400 `VALIDATION_ERROR` about base64 decoding. The failure came from the fixture's media, which the pre-fix redactor corrupted. Auth and transport were accepted with no 403 or BotGuard rejection. Not observed: `UpdatePrompt` and `DeletePrompt`. |
| H3 | Errors use `[,[code,"msg"]]` | **true** | The 403 and 400 replies decoded through `wire.parse_error`, with messages such as "The caller does not have permission" and "Invalid value at 'prompt.chunked_prompt…'". |
| H4 | BotGuard token not bound to content | **false** (follow-up session) | `scripts/spikes/tts_rewrite.py` on the speech page: the swapped text with a fresh page-minted token got 403 `[,[7,"The caller does not have permission"]]`. The control (same path, original bytes) got 200 with 2.08 s of audio. The token covers the request content. |
| H5 | Video returns a pollable operation | not observed | No video was generated. |
| H6 | Inline attachments accepted | partial | `CreatePrompt` carries images inline as `prompt.chunked_prompt.chunks[].inline_image.data`, which is base64 bytes. Upload paths for image editing and transcription were not observed. |
| H7 | CountTokens and ListModels work over HTTP | **true** | Both returned `http-ok`: `CountTokens` 4/4 and `ListModels` 2/2. |
| H8 | Catalog metadata comes from one RPC | **likely true** | One `ListModels` response (99 KB) lists 86 models across all picker categories: Gemini, Gemma, image (`nano-banana*`, `*-image`), Veo, TTS, transcribe, Live, Lyria (`lyria-3.5`, `lyria-3-*`), and agents (`antigravity-preview-*`, `deep-research-*`). It also contains price strings (`$`), paid markers and knowledge cutoffs. M2 must still map the field indices. |
| H9 | Lyria song generation is request/job | not observed | `lyria-3.5` is present in the catalog, but no music was generated. |
| H10 | Stars are server-side | **true** (follow-up session) | `UpdateUserPreferences` with field `[6]` = `[["models/<id>", [seconds, nanos]]]` and field mask `["starred_models"]`. Unstar sends an empty list with the same mask. |

## Transport per RPC (plain-HTTP replay, signed by `aistudio`)

| Method | Read-only | Replay verdict | Transport | Fixture |
|---|---|---|---|---|
| ListModels | yes | http-ok | http | ListModels/1–2 |
| ListPrompts | yes | http-ok | http | ListPrompts/1–4 |
| CountTokens | yes | http-ok | http | CountTokens/1–4 |
| GetPrompt | yes | http-ok (live probe 2026-11, no fixture: the reply is the user's private text) | http | none; synthetic builder in `tests/conftest.py` |
| GetUserPreferences | yes | http-ok | http | GetUserPreferences/1–2 |
| GetAiStudioBenefitTier, GetGdpProfileAndBenefits, GetLoggingContext, GetWorkspaceAppConfig, GetAppletGalleryConfig, GetPendingArenaInteraction | yes | http-ok | http | respective `/1` |
| ListApplets, ListRecentApplets, ListBundledApplets, ListAppletSecrets, ListUnsetAppletSecrets, ListAppletTrajectories | yes | http-ok | http (Phase 3 Build) | respective |
| ListIncidentsHistory, ListPromos, ListCodeAssistantFeatures, ListCloudProjects | yes | http-ok | http | respective |
| ListCloudApiKeys | yes | http-rejected (403, status 7) | out of scope (Dashboard) | ListCloudApiKeys/1 |
| ListCodeGenSuggestionCards | yes | http-rejected (403, status 7) | out of scope (Build) | ListCodeGenSuggestionCards/1 |
| CreatePrompt | no | http-reached (400, status 3) | http (likely) | CreatePrompt/1 |
| GenerateContent | no | http-rejected (403, status 7) with a stale token | **browser** | GenerateContent/1–2 |
| GenerateAccessToken, GenerateTitle, CreateApplet, ApplyFileSystemOperation, AutocompleteAppletPrompt, StoreRecentApplet, UpdateUserPreferences, CheckUserStatus, CodeAssistantOffline, Create, Log, ListImportedProjects | no/unclassified | skipped (not replayed) | undecided | respective |

`ListImportedProjects` was skipped because its name contains `Import`. The read-only classifier
is conservative on purpose.

## BotGuard

- **Token location:** the last element, index `[4]`, of the `GenerateContent` request array. It is a
  string of about 2,680 characters starting with `!`. Both captured requests (TTS and image) put it there.
- **Enforcement:** replaying `GenerateContent` with a stale token over plain HTTP returns 403
  PERMISSION_DENIED. Generation therefore needs a freshly minted token, which means the browser backend.
- **Route-rewrite spike (H4):** inconclusive, because the run timed out with no marker request.
- **`GenerateContent` scope:** the same method serves TTS (`gemini-3.8-flash-tts`, top-level length 5)
  and image generation (`gemini-3.1-flash-lite-image`, top-level length 11). The model is element `[0]`.
- **Chosen default strategy:** undecided until H4 is resolved.

## Account email

- No MakerSuite RPC response in the capture contained an email address.
- The account's display name and photo appear only as the owner field in `ListPrompts`,
  `CreatePrompt` and `ListApplets`.
- The email was only in the People API batch calls (`people-pa.clients6.google.com`). Those were
  deleted from the fixtures as personal data.
- `AccountInfo.email` therefore stays `None` unless M2 adds a People API lookup. It is not needed
  for any v1 command.

## Fixture caveats

- **Media bytes corrupted before the fix.** The pre-fix redactor corrupted base64 media in
  `CreatePrompt/1`, `GenerateContent/1` and `GenerateContent/2`, and in `Create/2`. Those runs are
  replaced with `<<base64 media omitted…>>` and `<<base64 fragment omitted>>` markers. The JSON
  structure is intact. Media payloads need a targeted re-capture before M4.
- **People API fixtures removed.** The 4 `other_people_pa_clients6_google_com_batch` fixtures were
  deleted: profile data, not AI Studio protocol.
- **Fake IDs are not wire-valid.** Redacted fixtures replace Drive and prompt IDs with `prompt_N`.
  Replays of ID-bearing requests therefore reach validation rather than succeed.

## Gate decision (spec §11)

- **Prompt-library RPCs over HTTP: yes for reads.** `ListPrompts` and `ListModels` succeed over
  plain HTTP. For writes, `CreatePrompt` passed auth and reached validation; success itself is not yet proven.
- **A BotGuard strategy works: not yet determined.** Generation is confirmed to need a fresh token (403 without one).
- **Decision: proceed to the M2 plan** (HTTP backend, model catalog, prompt library). It does not
  depend on BotGuard.
- **M3 (`ask` and generation) is gated** on three things, all done in a short session before M3 is planned:
  1. re-running the H4 spike;
  2. capturing a plain text chat;
  3. capturing prompt rename and delete.

  If neither BotGuard strategy works then, revisit spec §5.4 before M3.

## Follow-up session (2026-10-06, afternoon)

### H4 resolution: generation must be page-built

- **Swap run.** Route interception plus a text swap, with a fresh token minted by the page:
  **403**.
- **Control run.** The same interception path, sending the original bytes: **200**, audio
  returned.
- **Consequence.** Neither `RouteRewriteStrategy` (spec §5.4 #2) nor any "mint once, reuse" scheme
  can work. Generation requests must be built by the page itself, with the token minted for that
  exact content.
- **Proven route.** Drive the page UI (fill, select, Run) and capture the response from the
  network.
- **Remaining alternative.** `SnapshotCallStrategy`, calling the page's BotGuard function with our
  own body. It stays unexplored.

### TTS (speech page, `https://aistudio.google.com/generate-speech`)

- **Request** (`GenerateContent`, fixtures 1 and 3):

  | Field | Meaning |
  |---|---|
  | `[0]` | model |
  | `[1][0][0][0][1]` | text; inline expression tags such as `<gasp>`/`<laugh>` live inside it |
  | part `[40][1]` | style instruction |
  | `[3][4..6]` | temperature, topP, topK |
  | `[3][14]` | `[3]` (audio) |
  | `[3][15][0][0][0]` | voice, e.g. `Fola` |
  | `[4]` | BotGuard token |

- **Response.** A streamed list of chunks, `resp[0][i]`. Each chunk carries
  `[0][0][0][0][2] = ["audio/l16; rate=24000; channels=1", base64 PCM]` plus usage at `[2]`.
  Concatenating the PCM and adding a WAV header gives valid audio: fixture 3 is 10.56 s.
- **Page controls** (accessible names; `scripts/spikes/tts_controls.py`):
  - Text: "Create new dialog" opens the textbox "Speech block text".
  - Voice: "Speaker 1 - <voice>" opens the voice panel. The panel has a "Search voices" box;
    the filters Language, Gender, Pitch, Style and Use case; voice buttons by name (Tova, Bodi,
    Lumi, Sola, Koda, Nika, Tavi, …, with "View all N" groups); "New voice"; and sample playback.
  - Style: "Style" opens the textbox "Describe the voice style".
  - Expressions: "+ Expression".
  - Multi-speaker: "Add speech block".
  - Model: the button naming the current model opens the picker with a search box.
  - Run: "Run" (⌘↵).
  - Also present: "Get code", "Open voice settings", "Model settings".

### TTS end-to-end drive (`scripts/spikes/tts_drive.py`, `tts_voices.py`)

- **Headed Chrome works.** It drove model → voice → style → text and pressed Run (⌘↵ in
  "Speech block text"). The outgoing request carried exactly those choices (`[0]` model,
  `[3][15][0][0][0]` voice, part `[40][1]` style, text with `<laugh>`). Result: **200**, 4.64 s
  of audio.
- **Headless Chrome is refused for generation.** The identical request got **403**: BotGuard
  rejects headless. Reading the page, including the voice panel, works headless.
- **The viewport must be desktop-sized** (1600×1000). Below that the run-settings panel holding
  the model button is hidden.
- **Run by shortcut.** Clicking "Run" can be blocked by a leftover overlay. Pressing ⌘↵ (Ctrl+↵ off
  macOS) in the text box is reliable.
- **Voice panel behaviour:**
  - After clicking a voice the panel stays open; Escape closes it.
  - The speaker button then reads "Speaker 1 - <voice>".
  - Voice names come from the "Favorite <name>" / "Remove from favorites <name>" buttons.
  - 10 "View all N" groups each open a full list, with a back button.
  - Examples: Tova, Bodi, Lumi, Sola, Koda, Nika, Tavi, Kira, Ludo, Mako, Fola, Zephyr,
    Sulafat, Sadaltager, Varo.
- **Model picker.** The run-settings button label contains the current model id. The picker has a
  "Search" box. An option's label contains its model id.

### Speech style and voice-panel fixes (2026-10-07, free probes)

Each probe blocked GenerateContent inside the page (patched XHR/fetch) and read the request
body, so nothing was generated.

- **The style box saves after a delay.** Filling "Describe the voice style" then pressing ⌘↵ at
  once sent no style (0/3). After a 1–1.5 s wait: 10/11. After 3 s: 6/6. The box has its
  `input`/`blur`/`keydown` listeners from the moment it appears, and no storage changes when it
  saves, so there is no signal to wait on: `set_style` waits 3 s. When sent, the style is at
  `[1][0][0][0][40][1]`.
- **Voice cards can sit off-screen.** The voice panel is a sliding side panel with a blur
  backdrop. In a minimized window its cards were measured at x=1631 in a 1600-wide viewport. A
  pointer click there can land on the backdrop ("intercepts pointer events"). A favorited voice
  appears twice (Favorites and its group). Focusing the card and pressing Enter selected the voice
  every time (`Ui.activate`).
- **The current voice's card is named "<Voice> (Current)".** Right after the page opens the
  Speaker button has no label yet, so `select_voice` first waits for it.
- **The voice resets to Fola** on each page load: choosing a voice does not change the account.

### Image and music generation (2026-10-07)

Free probes blocked every request after Run inside the page. Then one approved real run of each
was made: one image ($0.034) and one clip ($0.04).

- **Pages.** `/generate-image` and `/generate-video` redirect to `/prompts/new_image` (Imagen) and
  `/prompts/new_video` (Veo 3.1). `/prompts/new_chat?model=<lyria id>` redirects to
  `/new_music?model=<id>`. `/prompts/new_chat?model=<gemini image model>` stays a chat page
  titled "Generate images with Nano Banana …".
- **Imagen** sends `GenerateImage = [null, prompt, <BotGuard token>, [count, null, "1:1"]]`. For
  this account it fails with HTTP 400 `[3,"Request contains an invalid argument."]` and the page
  shows "Failed to generate image". It is not offered.
- **Veo**: the page says "Upgrade to unlock Veo 3.1" / "Continue to upgrade", and Run sends
  nothing. It is not offered.
- **Gemini image models**: ⌘↵ in "Enter a prompt" sends `GenerateContent` with
  `["models/<id>", [[[[null, prompt]], "user"]], null, <config: [14] = [2, 1], [29] =
  [null, "1K"]>, <token>, …]`.
  - The response streams `[mime, base64]` at `chunk[0][0][0][0][0][2]` (`image/jpeg`, about
    450 KB), plus a large opaque signature at part `[14]`.
  - The finish reason (1) is in the last chunk. It took 15.3 s minimized.
  - No API-key prompt appeared.
  - **The run shortcut is an account setting** (2026-10-29, free probes with the request blocked
    in the page). One account's Run button reads "Run ⌘↵" (`Run keyboard_command_key
    keyboard_return`), another's reads "Run ↵" (`Run keyboard_return`). On the second, ⌘↵ in
    "Enter a prompt" sent nothing and `generate image` timed out after 180 s, while focusing Run
    and pressing Enter sent `GenerateContent`. `ImagePage.run` therefore presses the Run button.
- **Lyria**: the prompt sits behind a "Describe the music you want to generate…" button, which
  reveals the "Prompt input" box. "Generate" runs it (⌘↵ does nothing there).
  - The request is `["models/<id>", [[[[null, prompt]], "user"]], null, <config [14] = [3]>,
    <token>]`.
  - The response is a text part (`"<instrumental>"`, or the lyrics), then
    `["audio/mpeg", base64]` (MP3), then finish 1. It took 18.7 s.

## Build create/update discovery (`scripts/spikes/build_drive.py`)

- **A minimized window works.** Both create and update succeeded from a **minimized** Chrome window,
  each returning 200 from `CodeAssistantOffline`. BotGuard accepts a backgrounded browser, so the
  background-daemon design for generation is viable.
- **Create, step by step:**
  1. Fill the idea in the `/apps` prompt box and press ⌘↵.
  2. `CreateApplet` runs; it carries no BotGuard token.
  3. `CodeAssistantOffline` runs; it carries a BotGuard token.
  4. The page streams progress through `StreamCodeAssistantOfflineGeneration`.
  5. `ProvisionAndInitializeApplet` (Cloud Run preview host) and `SaveApplet` follow.
  6. The URL becomes `/apps/<uuid>`.
- **Update.** Type into the app editor's prompt box and press ⌘↵: a second `CodeAssistantOffline`.
- **Editor controls.** The editor has per-file buttons ("Open index.html", "Open src/App.tsx",
  "Open src/index.css", "Open metadata.json"), "View changes", "Restore code from this checkpoint",
  "Copy app", and sharing and publish settings. It has no "Code" tab. How file contents are
  fetched for export is still to be identified from these fixtures.
- **The builder renamed the app.** After the update the agent renamed "TapCount" to
  "Tally - Simple Big Button Counter".
- **Never recorded:**
  - `ListAppletSecrets` returns each Build app's secrets, including the provisioned
    `GEMINI_API_KEY`, **base64-encoded**.
  - Cloud console calls carry project and billing details.

  The redactor also decodes base64 and redacts any credential found inside.
- **Editor Send is disabled while loading.** On a freshly opened `/apps/<id>`:
  - The chat box ("Make changes, add new features, ask for anything") appears about 6 s after
    navigation, once `ProvisionAndInitializeApplet` and `LoadCodeAssistantInteractionHistory`
    have run.
  - Its **Send** button stays `aria-disabled=true` for about 1 s more.
  - ⌘↵ pressed in that window is silently ignored; the text stays in the box and nothing is sent.
  - `app prompt` therefore waits for Send to be enabled before submitting.
  - The `/apps` create page has no Send button, and an immediate ⌘↵ works there.
- **Changed 2026-10-29 (free probes, minimized, writes blocked in the page).**
  - The `/apps` box is now `<div role="textbox" contenteditable="plaintext-only">` ("Describe
    an app and let Gemini do the rest"), with no `<textarea>`. The editor still has a textarea.
  - `/apps` now has a **Send** button. On an account set to run with Enter ("Run ↵"), ⌘↵ there
    only sends `AutocompleteAppletPrompt`; Send sends `CreateApplet`. Both submit through Send.
  - Before `CreateApplet` the page calls `ListImportedProjects`, `ListCloudProjects` and
    `ListCloudApiKeys`, and on one account also `GenerateCloudApiKey` and `CreateCloudProject`
    (blocked in the probe, so their effect is unknown).
  - Headless, the page stops after `ListCloudApiKeys` (spinner; once "Failed to list API keys:
    permission denied"). Minimized it goes on, so headless probes of create are misleading.
  - `Waa/Create` (anti-abuse token, `waa-pa.clients6.google.com`) must not be blocked in a
    probe: without it neither create nor speech sends anything.
- **Create now builds two options (2026-10-29, one approved real `app create`).** After
  `CreateApplet` (200, app `a6af8f55…` "Tap Counter") the page sent no `CodeAssistantOffline`
  within 60 s, yet the app lists a run. Its editor shows "Option A" / "Option B" and "Waiting for
  both options to finish…", and streams several `StreamCodeAssistantOfflineGeneration` at once;
  `GetPendingArenaInteraction` and `ListCodeAssistantOfflineGenerations` load on open. The RPC
  that starts the two runs is not mapped yet. The app had no saved code when checked.
- **The two options ("arena"), mapped by free probes with every write blocked in the page.**
  - `GetPendingArenaInteraction([app])` → `[1, [[option_app, run, x], [option_app, run, x]]]`.
    Each option is its own hidden app (not in `ListApplets`; `app export` says "no app"), with
    its own run. `GetApplet(option_app)` has a snapshot time at `[0][13]` once it is built.
  - Each run streams as `StreamCodeAssistantOfflineGeneration([run, null, null, option_app, 1])`.
    The page only notices a finished option through this stream; block it and it waits forever.
  - When both are built the page shows "Pick an option to preview", "Preview Option A" and
    "Skip comparison". Previewing shows "Select Option A" and "Exit variant preview". Select
    opens "Why did you pick variant A?" (reasons: "Better instruction following", "Better design
    & aesthetics", "Better functionality"; Cancel / Submit).
  - Submit sends `ResolveArenaInteraction([app, 1, chosen_option_app, null, [s, ns] spent,
    "React", <engagement JSON: schemaVersion "arena-engagement-v6", arenaInstanceId,
    variantCount 2, outcome "PICK", …>])`. "Skip comparison" sends the same with `4` and the
    option shown first.
  - **The A/B letters are shuffled per page load**: the same app was "Option A" in one load and
    the first option of the other in the next. Choose by option app id, never by letter.
  - Unresolved, the parent app has no saved code, so `app export` fails.
  - **Keeping the first option works** (2026-10-29, approved live run of
    `BuildPage.keep_first_option` on `a6af8f55…`): it kept `f3b70e01…` (26 steps, 10 files), and
    the parent app then exported its 10 files. After the choice the parent has the code.
  - An option's stream sends one snapshot whose `[2]` lists every step so far (0..26), with the
    final `["model", …]` on the last; single builds sent one step per snapshot.
- **Create still sends `CodeAssistantOffline`** (probe with it blocked, app `91ad18c7…`): Send →
  `ListCloudProjects`, `ListCloudApiKeys`, `GenerateCloudApiKey`, `CreateCloudProject`,
  `CreateApplet`, then `CodeAssistantOffline` 0.2 s later and `GetPendingArenaInteraction([app])`.
- **A second approved real create was refused** (app `2a184cb5…`, nothing blocked):
  `CodeAssistantOffline` → 403 `[7,"The caller does not have permission"]` after 0.7 s, and
  `GetPendingArenaInteraction` → `[]`. The page showed "Permission denied. Please check your
  account permissions and project settings." with Retry, and the run "Canceled". The first real
  create two hours earlier did start two options. Build now appears to depend on the account's
  Cloud project and API key (the calls above); not confirmed.
  The same refusal came on a second account the same day (app `5044c008…`, 403 after 1.1 s).
  **Not the account:** right after, the user's own Chrome on that second account built a new app
  ("a page that says hello", one run "Gemini 3.8 Flash", no options). So the 403 is the
  automated Chrome being refused (as BotGuard refusals look, after many probe launches that
  aborted requests), not a Cloud project or API key the account lacks. Not every create builds
  two options.
- **The fixed CLI create works** (2026-10-29, approved real run on the second account, minimized,
  a few minutes after the refusals): `app create` → "Hello Big" `166dfe40…`, one run, status
  done, 60 steps, 18 files, 331 s; `app export` downloaded and verified all 18 files.
- **Drive access.** `ListPrompts` for an account that never allowed AI Studio to use Google
  Drive returns `[16, "OAuth error: unauthorized_client."]`. The History page shows "Allow Drive
  access" ("Allow access to Google Drive to load Prompts"); signing in again does not help.
- **Speech is unchanged** (2026-10-29): after "Create new dialog", ⌘↵ in "Speech block text"
  sends `GenerateContent` on both a "Run ⌘↵" and a "Run ↵" account.

## Export, chat gate, status, stars (`scripts/spikes/chat_export_discovery.py`)

- **Export is plain HTTP.**
  - `GetApplet([app_id])` returns the app; `[0][6]` is the latest snapshot time `[s, ns]`.
  - `GetCodeAssistantSnapshot([app_id, null, ts])` returns `[["model", summary, _, ts, [[path, sha256], …]]]`.
  - Each file is a plain `GET https://aistudio.google.com/_/upload/<app_id>/file/<sha256>` with
    session cookies only. The body is the raw file, and its SHA-256 equals the listed hash.
  - Both RPCs replayed `http-ok`.
- **Build keeps a code snapshot per builder turn** (2026-11-07, free read-only probes on five of
  the user's own apps; `app diff`).
  - `ListAppletTrajectories` gives one run per app (its id is the app id), so `app get` shows no
    per-turn data. `GetApplet` / `GetCodeAssistantSnapshot` give only the latest snapshot.
  - **`LoadCodeAssistantInteractionHistory`** (plain HTTP) has all turns. Request
    `[app_id, page_size, null, null, offset, app_id]`; response `[_, [step, ...], next_offset?]`.
    Steps are the agent's tool calls and thoughts. The step that ends a turn also has `[8]`, a
    snapshot in the same shape `GetCodeAssistantSnapshot` returns:
    `["model", "Snapshot from <start of the prompt>", _, [s, ns], [[path, sha256], ...]]`. Other
    steps have `[8]` null. `[16]` is an id shared by the steps of one turn.
  - **Pages run newest first**; inside a page the steps are oldest first. `[4]` of the request is
    the offset of the page to read; `[2]` of the response is the offset of the next, older page,
    absent on the last. `page_size` does not count steps: size 100 returned 73 of an app's 84
    steps and size 30 returned 16, 24, 24 and 20 steps. Following the offsets until none is left
    always gave every step once (no overlap). A turn's snapshot is the one `[8]` per turn.
  - Counts seen: 2, 2, 18, 1 and 2 turn snapshots. The last equals the app's current files in the
    two apps checked (`GetApplet` stamp, `app export`). The label is the start of the prompt,
    cut off; an app made while the builder ran two options (arena) had a timestamp as its label.
  - **Old files stay downloadable**: `GET /_/upload/<app>/file/<sha256>` for a file that a later
    turn replaced returned the old bytes, and their SHA-256 matched. So a turn diff needs no
    stored copies: list two snapshots, download the files whose hashes differ.
  - Not mapped: how a manual edit in the Build code editor shows up in the history, and whether
    "Restore code from this checkpoint" rewrites it. `app diff` reads whatever snapshots exist.
- **Playground chat is gated by an API key.** On a new chat (default model, with Code execution,
  Search and URL context switches all on by default), pressing Run calls `BatchGetProjectUsageLimits`
  and opens **"Link an API key"** ("Your project does not have an API key yet"; choose a project,
  "Create key and link", "Set up billing", "Link API key"). No `GenerateContent` is sent. Speech
  generation earlier did not hit this gate, so it is per model.
- **`ListIncidentsHistory`** returns incidents: `[id, title, _, [[state, "YYYY-MM-DD HH:MM",
  [epoch], message], …], severity?, [products]]`. Plain HTTP works.
- **Account tier calls are opaque.** `GetAiStudioBenefitTier` returns `[1]`,
  `GetGdpProfileAndBenefits` returns `[1]`, and `GetUserRestrictions` returns `[]`. They carry no
  user-meaningful limits, so no `account` command for now.
- **Never recorded:** `EvaluateTargeting` sends bare billing-account ids. The redactor now also
  masks bare `XXXXXX-XXXXXX-XXXXXX` ids.

## Google Flow (flow.google.com) discovery (2026-10-07)

Free probes were read-only or blocked every request after Run inside the page. Then **one
approved real video** was made: Veo 3.1 Lite, 8 s, x1, which cost 10 credits (1,050 → 1,040).
The scratch scripts live in `/tmp` and are not kept.

- **Access.** The saved Google session opens Flow signed in. The account shows "PRO" (Google AI
  Pro), and the account menu reads "1,050 Google Flow credits". No API key is involved.
  `flow.google.com/?pli=1` lists projects (`/project/<uuid>`); new projects are titled by date.
- **RPC.** The app uses Google `batchexecute` at
  `flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=<id>`. The body is
  `f.req=[[[rpcid, "<json>", null, "generic"]]]&at=<xsrf>`, and the response is framed as
  `)]}'`, then a length, then `[["wrb.fr", rpcid, "<json>"…]]`.
- **Agent.** The agent chat is
  `…/google.internal.labs.aisandbox.proto.flow.agent.v1.FlowCreationAgentService/StreamChat`.
  An approval is sent as a chat message
  `[session, [[[["Approve"]]]], ["projects/<id>", null, [<~2.4 KB token>, 1], null, null, 2], null, 1]`.
  The token is reCAPTCHA (the page footer says "protected by reCAPTCHA"), so generation is
  page-driven.
- **Project page.** It is agent-only.
  - **Editor:** the prompt is a ProseMirror editor (`flow-rich-text-editor.prompt-input
    .ProseMirror`, placeholder "What do you want to create?"). Playwright `fill` does not reach
    it; focus plus keyboard typing does.
  - **Title:** "Editable text" is the **project title** input, not the prompt.
  - **Buttons:** "Start generation", "Add media menu" (Upload, New collection, Create character,
    New scene), "Add ingredients to the prompt box", "Agent instructions", and a `tune` settings
    button.
- **Tune panel (defaults).**
  - **Agent spending:** "Always: agent will ask for confirmation before generating media" /
    "Never: agent will generate media and spend credits automatically".
  - **Image:** aspect 16:9 / 4:3 / 1:1 / 3:4 / 9:16, outputs x1–x4, model "Nano Banana 2.1" or
    "Nano Banana Pro".
  - **Video:** aspect 16:9 / 9:16, outputs x1–x4, model "Omni 1.1 Flash", "Veo 3.1 - Lite",
    "Veo 3.1 - Fast" or "Veo 3.1 - Quality".
  - **Watermark:** a "Visible watermarking" switch, but a visible watermark is required in this
    region.
  - **Keyboard only:** in a minimized window, pointer clicks on the panel and its options time
    out. Focus plus Enter works. Escape does not close the panel; reloading the page does.
- **Generation flow.**
  1. The agent restates its plan ("I'm going to generate an 8-second video … using Veo 3.1 -
     Lite").
  2. It asks permission in a `flow-permission-message`: "Would you like me to kick off this 1
     video generation, costing 10 credits?" The options are `role=radio` in the radiogroup
     "Permission options": **Approve / Always approve / Reject**. Focus plus Enter on "Approve"
     works.
  3. The question persists server-side: it was still waiting when the project was reopened later.
  4. After approval: "scheduled and is waiting in the queue due to high demand". A ▶ tile
     appeared after about 60 s.
- **Media records.**
  - `bOKtO`, `jwpduf` (polled every 5 s) and `as29s` return
    `[media_id, project_id, workflow_id, …, [[created], prompt, …, [null, [[model_key, 1, null,
    null, 2, 1]], [[prompt]], null, 1], null, [status], 1, <poster url>, [], null, <bytes>], …,
    [null, null, [<seconds>]]]`.
  - Model key `veo_3_1_t2v_lite`; status 2 = running, 3 = done; 8 seconds; 1,285,983 bytes.
  - `jwpduf` starts with `[null, <credits left>, …]` (1040 after the run).
- **Downloads.** `as29s` holds signed CDN links
  `https://flow-content.google/{video|image}/<media_id>?Expires=…&KeyName=labs-flow-prod-cdn-key&Signature=…`,
  valid for about 6 h. A plain GET **without cookies** returns `video/mp4` (1280×720, "Veo"
  watermark) or the `image/jpeg` poster.
- **Characters** (`/project/<id>/character`): "Build and reuse characters for consistent videos".
  - Starters: archetypes (Eccentric, Professional, Wildcard, Familiar, Wicked, Fantastical).
  - Inputs: Upload and Add from project.
  - Controls: "Format", "Select model family" (Nano Banana Pro / 2 Lite / 2.1), and its own
    "Start generation".
- **Ingredients panel.** Tabs All / Images / Videos / Voices / Characters / Avatars / Uploads,
  "Upload media", "Add to prompt", a "Select project" picker, and "Trim start/end" sliders for
  video ingredients.
- **Tools** (`/project/<id>/tools`): My Tools / Community / Templates. Out of scope.
- **Prices** (third-party, consistent with the observed 10): Veo 3.1 Lite 10, Fast 20, Quality
  100; Omni Flash 4–15 depending on resolution and length.

### Flow core build, live findings (2026-10-07)

- **Saving tune settings.** Changes in the tune panel are kept only after its **Save** button,
  which sends `Kcr7Ub`. Without Save, a reload brings back the old defaults. `apply_defaults`
  presses Save, waits for `Kcr7Ub`, reloads, then reads the settings back.
- **The permission request is structured, but thin.** The `StreamChat` stream carries
  `ask_for_permission` with only `num_videos`, `num_images`, `total_cost` and `num_total`. The
  model, length and aspect are sent only after Approve, in the job record. The agent does not
  always restate its plan in text (one run said "using Veo 3.1 - Lite", a later one only asked
  the price question). So, before spending, aistudio checks:
  - kind, count and cost from the quote;
  - model, aspect and outputs from the saved and re-read settings;
  - the length after the job, as a warning.

### Flow plan B discovery: lists (2026-10-08, free)

- **Projects:** `UpteDb` is loaded by `flow.google.com/`. Its payload `[0]` is a list of
  `[project_id, [title, null, [created_s, ns], thumbnail_url?, thumbnail_media_id?]]`, with titles
  such as "aistudio" and "Oct 07 - 13:57".
- **Project contents:** `Zzl0ze` is loaded by `/project/<id>`.
  - `[1]` holds workflows: `[workflow_id, null, null, [title, [created], null, null, media_id, …,
    [updated]], project_id]`.
  - `[2]` holds **media records**, in the same shape as `as29s`, including the signed
    `flow-content.google` links.
  - `[3]` holds **voices**, e.g.
    `["achernar", 3, "Achernar", ["achernar", …, [["Achernar", "Female, soft, high pitch", true, <sample url>]]]]`.
  - `ngNC2` repeats the project title and its thumbnail media id.
- **Paid check (CLI, approved):** `flow video -m veo-3.1-lite --duration 8 --max-credits 10`
  finished in 96 s. Credits went 1,040 → 1,030 and the downloaded MP4 was 2,286,873 bytes.
- **Compact prompt box.** Flow can show the prompt box collapsed, with an "Expand" button and an
  "Agent" chip. "Start new session" appears only after Expand. `new_session` expands first.
- **Attachments are media ids.** The `StreamChat` request lists attached media next to the prompt:
  `[[[[prompt]]], [[media_id, …]]], ["projects/<id>", null, [<token>, 1], …]`. Frames and
  ingredients are therefore referenced by Flow media id.
- **Upload.** The working route was pointed out by the user. One test upload was made with their
  OK.
  1. Open the prompt box's **+** ("Add ingredients to the prompt box") and choose **Upload media**.
     Only a dispatched `click` event opens the file chooser; Enter and Space do nothing. Neither
     "Add media → Upload" nor a drop does.
  2. Set the file. A dialog appears: **"Rights to use this image: Make sure you have the necessary
     rights to any content or files that you upload, including content of minors…"** with
     **Cancel** and **I agree**.
  3. After **I agree**, the page refreshes its reCAPTCHA token (`/recaptcha/enterprise/reload`),
     then uploads with batchexecute **`maseQ`** (about 640 KB for a 450 KB JPEG, so base64), then
     calls `as29s` for the new media.
  4. The upload becomes a workflow titled with the file name ("apple.jpg") and a media record in
     `Zzl0ze[2]` (here `91f49a6c…`).

  The CLI may press "I agree" only with an explicit `--i-have-rights` for that run (user
  decision).
- **Expiry.** A banner reads: "Your oldest creations will expire soon. Opt-in to keep them around."

### Flow plan B discovery: extend, scenes, characters (2026-10-08, free)

- **Scenes.** "Add media → New scene" (a dispatched click on the menu item) creates and opens
  `/project/<id>/scene/<scene-id>`. The probe left an empty scene, "Untitled Scene 10-08
  01:38:21", in the "aistudio" project.
  - The editor lists the project's clips by title as buttons ("apple.jpg", "Red apple rolling on
    table").
  - Controls: "Add clip", "Zoom in/out", "Toggle aspect ratio", playback, "Download scene",
    "Move to trash", "Done editing scene", and a prompt box with "Start generation".
- **Extend.** Not found yet. A dispatched click on a video tile opens no detail view, and the
  visible actions show "Reuse prompt" but no "Extend". It may sit behind a real click or hover on
  the tile, or be an agent request with the video attached (attachments are media ids).
- **Characters** (`/project/<id>/character`).
  - The description goes into the same ProseMirror editor. The model picker reads "Nano Banana
    2.1".
  - The page also has "Upload" and "Add from project".
  - A dispatched click on "Start generation" (with every request blocked) sent nothing. The real
    trigger and its cost prompt are still unknown.

### Flow plan B discovery: characters and extend spend directly (2026-10-08, free, blocked)

- **Tile ⋮ menu** (on a hovered media tile): Favorite, Reuse prompt (the ⟲ icon), Add to scene,
  Add to prompt, Download, Copy, Rename, Share, Publish to YouTube, Set project cover, Flag
  output, Move to trash. There is no Extend here.
- **Video editor.** A real mouse click on a video tile opens `/project/<id>/edit/<workflow_id>`.
  - Controls: Save frame, Download, Save to projects, Reuse prompt, the timeline's **Add clip**,
    and a prompt "Describe how to edit this video…" whose model is Omni 1.1 Flash (an edit).
  - **Add clip** opens a menu with "Add clip" and **"Extend (Veo 3.1 - Lite)"**; the model
    follows the video default. Extend shows "Prompt to extend: What happens next?" and the
    timeline previews 8 → 16 s.
  - "Start generation" sends `rqZuUc` = `["projects/<id>", [workflow_id], null, null, 2]`, then
    (blocked here) the generation. **No credit quote is shown.**
- **Characters.** "Start generation" sends `C4BZMd` = `[[project_id, null, null, [1, "Untitled
  character", []]]]`, which creates the character record (`/character/<id>`). It then sends
  **`ogiZ0b`** directly: `[…, 3, "BELUGA", …, [<reCAPTCHA token>, 1]], [[[prompt]]], …`. There is
  no agent and no quote; the page shows "image 99%".
- **Consequence:** plan B's character and extend commands cannot approve against Flow's quote.
  They need a known price and an explicit budget, plus a credit check before and after.
- **Leftovers in the "aistudio" project from these probes:** an empty "Untitled character"
  record and the empty scene.

### Flow plan B: measured costs and result shapes (2026-10-08, approved real runs)

| Action | Model | Credits (before → after) |
|---|---|---|
| Character from a description | Nano Banana 2.1 | **0** (1,030 → 1,030) |
| Extend an 8 s clip by 8 s | Veo 3.1 Lite (`veo_3_1_extension_lite`) | **10** (1,030 → 1,020) |

- **Character.**
  - `C4BZMd` → `[[project_id, character_id, null, [1, "Untitled character", []], null, null,
    [created], [updated]]]`.
  - `ogiZ0b` (BELUGA, the prompt, a reCAPTCHA token) → an image media record with a
    `flow-content.google/image/…` link and size `[1376, 768]`.
- **Extend.**
  - `rqZuUc` `["projects/<id>", [workflow_id], null, null, 2]` creates a **scene** ("Untitled
    Scene <date>") holding the source clip. `uwAyfb [scene_id, project_id]` reads it back.
  - `fZytfe` starts the extension:
    `[[[[null, source_media_id, 169, 192], [null, null, [[[[prompt]]]]], "veo_3_1_extension_lite", …`.
    Its reply is `[null, <credits left: 1020>, [[workflow "Apple rolls off table" …]], [[media
    record …]]]`, so the credits are charged at the start.
  - The result is a new 8 s clip (its own media id), plus the scene joining both clips
    (downloadable with "Download scene").

### Flow plan D discovery: names, photos, character attachments, scenes (2026-10-08, free)

Every probe here spent nothing (credits 1,010 before and after). Requests that would generate were
blocked; the RPCs that went through are free.

- **Project contents, more slots.** `Zzl0ze` (8 entries) also holds:
  - `[4]` **scenes**: `[scene_id, title, null, [created], [updated], 2, null, []]`.
  - `[5]` **characters**: `[project_id, character_id, null, [1, name, [[[ref_workflow_id]]]],
    image_media_id, [w, h], [created], [updated]]`. A character never given an image has
    `[1, name, []]`, `null`, `null`.
  - `[6]` **scene clips**: `[[workflow_id, null, null, [title, [created], null, null, media_id,
    …], project_id], scene_id, [position, [seconds], [], [seconds], [1]]]`, where `position` is
    `null` for the first clip and `1` for the second.
- **Rename a character.** The "Character name" input (or "Edit name") sends `rzMKMb`:
  `[[project_id, character_id, null, [1, name]], [["entity_info.display_name"]]]` (a field
  mask). It returns the character record. Sent from the page with its own session (a no-op
  rename to the same name), it returned 200 and the record with a new update time.
- **Character from a photo.** On the character page, "Add from project" opens a picker (Images /
  Uploads tabs, options by file name, "Add media").
  - On a new character page, "Add media" sends `C4BZMd` (create, as for a description), then
    `Sc7aEb`: `[photo_media_id, null, null, project_id, null, null, null, [null, null,
    [character_id, [0]]], null, <client UUID>, <client UUID>]`.
  - `Sc7aEb` copies the photo into a new workflow (titled with the file name) and media, and
    makes it the character's image. No generation runs, and it is free. Afterwards the page shows
    "Portrait" in place of Upload / Add from project.
  - The probe linked `apple.jpg` to the empty leftover character `88c8e5c5`, which now has an image.
  - Typing a description and "Start generation" then sends `ogiZ0b` (a Nano Banana generation from
    the description), which was blocked.
- **Characters as ingredients.** The prompt box's + panel has a **Characters** tab
  (`mat-list-item`, `role=tab`). Characters are `role=option` buttons named by the character name
  only, and the thumbnails are opaque `lh3.googleusercontent.com` links (no ids). Clicking an option
  attaches it at once and closes the panel (there is no "Add to prompt").
  - `StreamChat` then carries the character **by id in its own slot**: `[session, [[[[prompt]]],
    null, null, [[character_id]]], ["projects/<id>", null, [<token>, 1], null, null, 3]]` (media
    attachments use slot 1).
  - A quote with a character attached (Omni 1.1 Flash default) was 15 credits; it was rejected.
- **Stitching ("Download scene").** The scene editor's "Download scene" sends `GjQLTd`
  `[[[media_id, null, [], [seconds]], …]]` (the clips in order), which returns a job name
  `[null, [["projects/<n>/locations/<region>/jobs/<uuid>"]]]`. The page then polls `IxdSwd`
  `[[[job]]]` every 3 s: `[2, "", "", 0]` while running, then `[3, "", "", 3, <base64 MP4>]`.
  - Two 8 s clips gave a 14,065,014-byte MP4 in about 15 s; the page saves it from a `blob:` URL.
  - `GjQLTd` needs no scene record: from the project page it accepted any clips by media id.

### Flow plan E discovery: hidden copies and attached media (2026-10-08, free)

- **Character images are hidden copies.** A photo character's image is a copy that `Zzl0ze[1]`
  lists under the photo's file name. Example: "apple.jpg" appears three times (`91f49a6c`, the
  upload, plus `1306ca3e` and `938a64f3`, two characters' images). Each title still shows **one**
  tile in the project grid and one option in every + panel tab (All, Images, Uploads). The extra
  ids are exactly the characters' `media_id`s (`Zzl0ze[5][4]`).
- **Attached media in the request.** Attaching "apple-start.jpg" with its tile's "Add to prompt"
  sent `StreamChat` message `[[[[prompt]]], [["ea396dda…"]]]`: slot 1 lists the attached media
  ids (the original upload, not the copy). Characters use slot 3 (plan D).
- **Two attachments (plan E review check, free).** Attaching "apple-start.jpg" then "apple.jpg"
  by their tiles sent slot 1 `[["ea396dda…"], ["91f49a6c…"]]`, one entry per media **in attach
  order**. The quote was 10 credits and was rejected.
- **Tiles below the window.** Once the project held more media, those two tiles sat at
  y = 1,290 and 1,667 in a 1,000 px viewport. A mouse hover at their box never reached them, so
  their ⋮ menus never opened. Scrolling the caption into view first fixes it.
- **The Characters tab acts on its highlighted item.** The first option is highlighted
  (`asset-item-active`). A dispatched click on the third option ("Paper boat") attached nothing,
  and focus plus Enter on it attached the **first** character (`21f9fe8d`, caught by the slot-3
  check). Typing the name into "Search assets" leaves it as the only, highlighted option, and the
  click then attaches it (slot 3 carried `5f54e5a5`; quote 10 credits, rejected).
- **Answered and superseded requests stay in the chat** with `aria-disabled` radios. One run with
  a character showed two 10-credit requests: the first disabled, the second waiting. Approve and
  Reject must act only on enabled radios. Before Approve, aistudio checks that the waiting
  request shows the cost it checked ("costing N credits").

### Flow plan F discovery: free generations, personality, avatars, music, tools (2026-10-08)

- **Free generations skip the quote.** With "Confirm before generating: Always", a Nano Banana 2.1
  image request (0 credits) was generated at once, with no permission request.
  - Two quote-only `flow image` runs made 1 and 2 images; credits stayed at 1,010, and aistudio
    reported `AGENT_REPLY`.
  - The `StreamChat` stream carries a tool call `["generate_image", "generate_image",
    [[["model_usage_key", [null, null, "BELUGA"]], ["aspect_ratio", …], ["prompt", …],
    ["model_display_name", [null, null, "🍌 Nano Banana 2.1"]], …]], <placeholder>]`.
  - It then carries a tool result with the same name and `[["media_id", …], ["display_name", …],
    ["status", [null, null, "success"]], ["workflow_id", …], …]`.
  - The whole stream arrived in about 47 s; the media record (`bOKtO`) came at about 41 s.
- **Personality.** The character page's "Character personality" text box sends `rzMKMb`
  `[[project_id, character_id, null, [1, null, [null, null, "<text>"]]],
  [["entity_info.character_info.personality_notes"]]]` (blocked in the probe).
  - Reply (2026-10-09, free; "Paper boat"'s own text written back): the character record
    `[[project_id, id, null, [1, name, [refs, null, "<notes>"]], null, null, [created],
    [updated]]]`. aistudio compares the notes at `[0][3][2][2]` with what it sent.
  - The project read (`Zzl0ze` `[5]`) keeps the same record, so the notes are at row `[3][2][2]`.
- **Voice.** Choosing a voice in "Select a voice" (30 voices, plus a "Describe the voice
  performance style" box) sent nothing, and neither did "Close" or "Done". No save call was
  found.
- **Character model picker:** Nano Banana Pro, Nano Banana 2 Lite, Nano Banana 2.1. Only 2.1
  has a measured price (0).
- **"Create body"** opens Upload / Add from project for a body reference; generating it is not
  measured.
- **Avatars:** "Create my avatar" asks for a recorded selfie video and a few spoken words
  (experimental, English only). This is not automatable.
- **Flow Music** is a separate site (`flowmusic.app`). **Tools** (`/project/<id>/tools`) is a
  builder: My Tools / Community / Templates / Create New.
- **Omni edit.** A clip's editor names "Omni 1.1 Flash" for edits; its price and whether it
  asks first are not measured.
- **Fresh uploads (user-confirmed rights, a synthetic gradient PNG).** The upload became media
  `d2780832`. Right after "Upload media" the + panel stays over the grid, so the new tile's ⋮ could
  not be reached; a reload fixes it, so aistudio now uploads everything first. Each tile's image
  carries its id (`<img … data-media-id="d2780832…">`). A quote with `--start-frame d2780832…` was
  10 credits, carried that exact id, and was declined.

### Flow paid measurements (2026-10-08, user-approved)

| Action | Model | Credits (before → after) |
|---|---|---|
| Video with a character (`--character "Paper boat"`) | Veo 3.1 Lite, 8 s | **10** (1,010 → 1,000), quoted |
| Edit an 8 s clip ("make the video black and white") | Omni 1.1 Flash (`abra_edit`) | **20** (1,000 → 980), **no quote** |
| Character from a description | Nano Banana Pro | **0** (1,030 → 1,030) |
| Character from a description | Nano Banana 2 Lite | unclear (made; the after-read failed, and credits rose 980 → 1,030 for an unknown reason) |
| "Create body" for a character | Nano Banana 2.1 | **0** (1,030 → 1,030) |
| Edit an 8 s clip through `aistudio flow edit` ("old sepia film") | Omni 1.1 Flash | **20** (1,030 → 1,010) |
| An 8 s video (quoted) | Veo 3.1 Fast | **20** (1,010 → 990) |
| Character from a description (clean re-measure, reads right around it) | Nano Banana 2 Lite | **0** (990 → 990) |

- **Omni edit.** The clip editor's box ("Describe how to edit this video…", model chip "Omni 1.1
  Flash") generates **directly**: no permission request, no agent. Start sent `WuwhI`, `jIps6`,
  `mYWVGd` and `nzlxg` after a reCAPTCHA reload. The new clip (model key `abra_edit`, 8 s) showed
  up in `as29s`/`jwpduf`. A probe that blocked requests at Start broke Playwright's route handler
  (`Route.abort` TypeError) and left the request hanging; nothing was spent.
- **Extend follows the source clip.** With the video default set to Veo 3.1 Fast, a Lite clip's
  Extend menu and panel still said "Extend (Veo 3.1 - Lite)". The panel has no model picker. No
  project holds a Fast or Quality clip, so measuring extend on those needs one generated first.
- **Credits can rise on their own.** Between the edit (980) and the next read, credits went to
  1,030 (+50). The account menu shows only the total. A before/after reading is trusted only
  when both reads sit right around one action.
- **Character model picker.** "Select model family" → `menuitem` "🍌 Nano Banana Pro" (or 2 Lite or
  2.1) switches the picker for this character. Start then sends `C4BZMd` + `ogiZ0b` as for 2.1.
- **Create body.** On a character page, "Create body" switches the prompt box to body mode. The
  first time it shows Upload, Add from project, an Ingredient chip and Clear prompt. For a
  character that already has a body, only the "Ingredient" button appears, so that is the
  body-mode marker. Typing a prompt and pressing Start sent
  `WuwhI`, a reCAPTCHA reload and `ogiZ0b`. The reply is the body image (a new media), at 0
  credits on Nano Banana 2.1.
- **Extend is always Veo 3.1 Lite.** On a Lite clip with the default set to Fast, and on a Fast
  clip (`5f09b8eb`) with the default at Omni, the Extend menu offered "Extend (Veo 3.1 - Lite)"
  both times. Flow offers no Fast or Quality extension, so neither was measured.
- **Two uploads in one run.** Right after the second upload, a reload listed the project without
  it, so its tile caption never appeared and the attach timed out (nothing was sent). aistudio
  now reloads until every uploaded file's tile is shown. Re-run: both uploaded, attached in
  order, 10-credit quote, declined.

### Flow settings restore after a timeout (2026-10-09, free probes)

- A paid Veo 3.1 Fast run queued for more than 10 minutes. aistudio's 600 s wait ran out, and
  restoring the video settings (Fast 9:16 back to Omni 16:9) then failed. The clip finished later.
- These did **not** reproduce the failure:
  - saving settings while a free image generated;
  - the Fast 9:16 → Omni 16:9 round trip on its own;
  - saving after the project page sat open for 11 minutes.
- The remaining difference is a paid video still queued, which was not re-run, to avoid spending.
- **Change:** a failed restore is retried once on a freshly loaded project, and the warning now
  carries the reason. `flow video` also waits 1,200 s by default (images still 600 s).
- **Paid re-test (2026-10-09, user-approved, 10 credits).**
  - Run: Veo 3.1 Lite, 9:16, `--max-credits 10 --timeout 30`. aistudio stopped waiting while the
    clip was still generating (`status: timeout`).
  - The restore (Lite 9:16 → Omni 1.1 Flash 16:9) worked on the first try, in 8.6 s, with no
    warning. The clip finished and downloaded.
  - So a paid video still generating does not by itself break the restore. What remains is the
    original case: about 10 minutes of waiting with a Fast clip queued.
  - That cannot be forced (a Lite clip finishes in a minute or two), so the retry and the reason
    stay as the mitigation.
  - Free quotes vary: one of two identical quotes planned "2 generations, mixed" (likely a start
    image plus the video) for 10 credits. aistudio flagged the kind and count mismatch, which is
    why a paid run would have rejected that plan.
  - Flow's balance rose from 970 to 1,010 over this run, so balances cannot confirm a charge.

## AI Studio transcription and image editing (2026-10-09, free: GenerateContent blocked)

- **Transcribe page.** `/prompts/new_chat?model=gemini-3.5-transcribe` stays a chat URL showing
  "Turn speech to transcriptions".
  - Controls: Drive, Upload, Record Audio, an `input[type=file]` that accepts `audio/*` (.aac, .aif,
    .flac, .m4a, .mp3, .ogg, .opus, .wav and more), and run settings switches "Word timestamps",
    "Speaker labels" and "Smart transcription", plus a "Custom vocabulary" input.
  - After a file is set, a "Remove media" chip and a **"Transcribe"** button appear.
  - "Transcribe" sent `GenerateContent ["models/gemini-3.5-transcribe", [[[[null, null, null, null,
    null, [<drive file id>]]], "user"]], null, [null, null, null, 32768, 1, 0.95, 64, …], <token>, …]`.
    There was **no API-key gate**, although the page shows "No API key selected".
  - Price (catalog): $2 per million audio tokens in, $12 per million text tokens out.
- **Image editing.** On an image model's chat page, "Insert images or files" offers Drive, Upload
  files, Camera and Sample Media. The page's `input[type=file]` accepts images, several at once;
  each attached file shows a "Remove media" chip.
  - Run sent `GenerateContent` with `[[[null ×5, [<drive file id>]], [null, "<prompt>"]], "user"]`.
    There was no gate.
- **Uploads go to Google Drive.** Setting a file calls `GetAppFolder` and Drive's `files` upload
  (and `CheckImage` for images), so the request names a Drive file id. AI Studio keeps the
  uploads in the user's Drive.
- **Live runs (2026-10-09, small quota).**
  - Transcription of a 5 s Vietnamese clip (macOS `say -v Linh`) returned its text in the part's
    **slot 22**, `[None × 22, [text]]`, not in slot 1.
  - "Custom vocabulary" is refused together with word timestamps ("custom_vocabulary is
    incompatible with word timestamps") and with speaker labels ("… with diarization"). The page
    turns both on by default.
  - With the vocabulary "Yuri Handmade", the brand was transcribed correctly.
  - An edit of a red/white checkerboard ("make the red squares blue") came back blue and white,
    and otherwise unchanged.
  - A run with the default switches (all on) sent the 270 KB clip **inline**: part
    `[null, null, ["<mime>", "<base64>"]]` (slot 2), not a Drive file id in slot 5. The run
    settings carried `[null, null, null, null, 1, 1]` in generation-config slot 31. aistudio's
    request check counts both forms as a sent file.
  - A 174 s, 7.7 MB AIFF (24 numbered paragraphs) was also sent **inline** (10.2 M base64
    characters). The reply was one slot-22 part with the whole transcript (504 words, end time
    174.1 s), plus an empty final chunk with the finish reason. Nothing was missing or repeated.
  - Every live transcript came in slot 22, also with the switches off. Text only in slot 1 would
    be a chat-style reply (e.g. a refusal); aistudio warns about it.
- **Audio types (2026-10-09, small quota).**
  - The transcribe page's input accepts
    `audio/*,.aac,.aif,.aiff,.alaw,.flac,.m4a,.mp3,.mulaw,.oga,.ogg,.opus,.wav,.mpeg,.mpg,audio/mpeg`.
  - Playwright labels files by name, so `.mp4` and `.webm` arrive as `video/*`. The page showed no
    chip for them ("did not take 1 file").
  - Labelled `audio/mp4` and `audio/webm`, both transcribed. The request carried
    `[null, null, ["audio/mp4" | "audio/webm", <base64>]]`.
- **Drive copies (2026-10-09, free probes, no run).**
  - Attaching a file still uploads it to Drive (`GetAppFolder`, then `POST
    content.googleapis.com/upload/drive/v3/files?uploadType=…&key=…`), even when the request then
    sends the audio inline. The reply is `{kind: "drive#file", id, name, mimeType}`.
  - The upload carries `Authorization: Bearer …` (an OAuth token the page fetches itself).
    `gapi.client.drive` is loaded, but `gapi.client.getToken()` is empty, and a direct
    `gapi.client.drive.files.get` returned 401.
  - So aistudio cannot trash its uploads without handling an OAuth token or the signed session
    against Drive. The session's permission check refused that, so the copies stay (README).
  - Runs did not appear in `aistudio prompt list`: these copies belong to no saved prompt.

## AI Studio's upload rights notice (2026-11-15, free probe, no run)

- `aistudio transcribe` failed with "AI Studio did not take 1 file(s)" on a 3 s AIFF that worked
  in October. The page, its file input and its accepted types were unchanged.
- Setting the file now opens a modal, "Start creating with media in Google AI Studio": confirm
  the rights to anything uploaded (including images of minors), follow the Prohibited Use
  Policy, and uploads "may be used to develop and improve Google products". Buttons: "Cancel"
  and "Acknowledge" (accessible name `Agree to the copyright acknowledgement`). While it shows,
  they are the only buttons in the accessibility tree, so the "Remove media" chip never appears.
- aistudio treats it like Flow's rights question: `--i-have-rights` presses Acknowledge;
  without it the command stops at once ("nothing was generated").
- Not yet seen: whether Acknowledge is remembered for the account, and whether the file goes
  through after it or must be set again. aistudio sets the file once more when no chip shows
  10 s after acknowledging.
- Image editing (`generate image --image`) uses the same file input and is assumed to get the
  same notice; it was not probed.

## Session cookies go stale after browser runs (2026-10-09)

- HTTP commands read `storage_state.json`, which only `aistudio login` wrote. Chrome rotates the
  Google session cookies while it runs, so after some browser runs the saved copy stopped
  working: a GenerateContent call failed with "Request had invalid authentication credentials"
  (`AUTH_ERROR`), although the Chrome profile was still signed in.
- Fix: `open_browser` copies the browser's cookies (`context.cookies()`, at most 10 s) into
  `storage_state.json` when it closes. `storage_state()` was not used, because it opens a helper
  page for every visited origin.
  - It keeps the saved account (`email`, `authuser`) and origins.
  - It never replaces a saved session with one missing `SID`/`SAPISID` (signed out), and never
    creates or repairs the file.
  - It reads the file after the cookies, just before the write, so a logout from another session
    meanwhile is not undone.
  - A failed save only logs its error type; no cookie values are logged.
- Verified live: after a free browser run, `aistudio auth check --test` went from `AUTH_ERROR` to
  `ok` without a new login.
- If the user signs into another account in aistudio's Chrome, HTTP commands now follow it (the
  saved `authuser` stays).

## Voice panel reads (2026-10-09, free probes)

- `voices list` returned 63, 53 and 52 voices on three runs, and once failed with "the page did
  not show what aistudio expected in time".
- The panel opens on a library view with 31 voice buttons and 10 "View all N" groups (N = 7, 5,
  8, 6, 6, 11, 7, 7, 6, 7).
- After "View all N", the library's 31 buttons stay for about 0.25 s, then the group's N show.
  The reader took the first non-empty read, which was often the stale library.
- `labels()` listed the buttons, then read each one. When the view swapped in between, reading a
  vanished button waited out Playwright's timeout, which caused the error.
- Fix: `labels()` reads all visible labels in one `evaluate_all` (Playwright's visibility rule:
  a non-empty box and no `visibility: hidden`). The library is read until two reads agree, and
  each group until exactly N voices show.
- Two runs after the fix both returned the same 70 voices; the earlier 63 had missed 7.

## Extending an extension (2026-10-09; free probes, one approved 10-credit run)

- `aistudio flow extend <id>` fails for a clip that is itself an extension: "no visible
  '[contenteditable=true]'", before Start, so nothing is spent.
  - The clip is not in the project list's workflows. Its own record names workflow `8263e7a5…`.
  - `/edit/<that workflow>` opens an empty editor (black stage, no clip, no prompt box).
- Extensions live in their **scene**. `/project/<pid>/scene/<scene-id>` has the prompt box and
  "Add clip" → "Extend (Veo 3.1 - Lite)".
  - The scene opens with the **first** clip selected: "Add clip" sits after it, and an Extend
    there would continue from clip 1.
  - Clicking a thumbnail of the last clip in the timeline (images below the player; clips are not
    buttons) selects it. The side panel then shows that clip's prompt, and "Add clip" moves to
    the end of the timeline.
- With the last clip selected, the normal `FlowPage.extend` steps ran (10 credits). The scene
  now joins three clips, and `flow scene download` gives one 23 s file (the clips are 8 s, 8 s
  and 7 s).
- Done in the CLI (plan L, 2026-10-10).
  - A clip with no listed workflow that is the last clip of a scene is extended through the
    scene page. aistudio clicks `.clip.is-last .clip-body`, requires `.clip.is-last.selected`
    and the clip's prompt in the panel, then reads "Extend (…)".
  - Any other clip without an editor gets "extend the last clip of its scene instead".
  - Live (free, no `--max-credits`): the newest clip went through the scene path and stopped at
    OVER_BUDGET "costs 10 credits". The middle clip got the new message.
  - Review hardening (2026-10-10, free).
    - The scene page counts its clips (`.timeline-contents .clip`, visible); a 3-clip scene showed
      3. aistudio requires the count to match the project read, so a clip shown but not yet
      listed can never be the one extended.
    - "What happens next?" is not on the scene page until Extend is chosen, so `extend()`'s panel
      check still tells the Extend box apart there.

## The minimized window's startup flash (2026-10-29, throwaway profiles, macOS)

- **A new Chrome shows its window while it starts.** It was about 1 s at full size before
  `Browser.setWindowBounds` could minimize it, then the Dock animation, once per command.
- **No launch hides it.** Off-screen `--window-position` is clamped onto a display (it landed on
  the external monitor above). `open -g -j` still lets Chrome make itself the front app. Hiding
  the app with `NSRunningApplication.hide` returned false.
- **A small window works.** `--window-size=500,375 --window-position=0,10000` with no launch
  viewport starts Chrome at its minimum size in the main screen's bottom-left corner, even when
  the profile last closed maximized. `page.set_viewport_size(1600x1000)` after the minimize
  keeps the window minimized and small, and the page lays out at 1600×1000.
- **Focus is a race either way.** Chrome kept the front after the minimize in 1 of 5 runs with
  the old launch and 2 of 5 with the small window.
- muse-mcp avoids windows by running headless; AI Studio generation refuses headless (TTS above).

## Saving a frame (2026-10-29; free probes, three saved frames)

- **"Save frame" is a button on both players**: a clip's editor (`/edit/<workflow>`) and a scene
  (`/scene/<id>`). An extension's own editor is empty, so its frames are saved from its scene.
- **It captures in the page and uploads.** The player draws on `canvas.video-canvas` (no
  `<video>` element). Save frame sends a reCAPTCHA reload, then **`maseQ`**, the upload call:
  `[[null, 22, null, null, null, project_id, null, "", null, null, [<token>, 1]], <base64 PNG>,
  "image/png", 1, null ×4, "Saved frame from <clip title>", null, <UUID>, <UUID>]`. There is no
  rights dialog. A probe that blocked `maseQ` created nothing.
- **Reply**: `[[media_id, project_id, workflow_id, …, [null, [… "image/jpeg"], [w, h]]],
  [workflow_id, null, null, ["Saved frame from <clip title>", [created], null, null, media_id],
  project_id]]`. Flow keeps it as a JPEG at the clip's full size: 1080×1920 for a 9:16 clip,
  1920×1080 for 16:9. Credits stayed at 1,020 for all three saves.
- **Frame-exact.** Each saved image matched exactly one frame of the downloaded MP4 (mean
  difference about 0.35 of 255; the neighbouring frames 2.4–6): 3.000 s (frame 72), the last
  frame (191 of 192), and an extension's 2.5 s (frame 60) saved through its scene.
- **Seeking.** A click on the timeline's ruler row (`.time-unit`, 8 px below its top) moves the
  playhead there. In a 1,600 px window the ruler shows 102 px per second and starts at x = 21,
  so about 4.25 px per frame. Arrow keys and End do nothing. The player shows
  `.timecode-value` and `.duration-timecode-value` as `MM:SS:FF` at 24 fps (3.5 s reads
  `00:03:12`). A click can land one frame early (3.25 s read `00:03:05`), so aistudio aims at
  the middle of the frame, reads the timecode, and corrects once.
- **Long scenes.** The ruler shows about 15 s; a click past the timeline's right edge missed (the
  timecode stayed). aistudio presses "Zoom out" until the frame is on screen.
- **A clip's record can say 8 s for a 7 s clip.** An extension listed with 8 seconds had 168
  frames. aistudio takes clip lengths from the timeline (clip boxes and the total timecode).
- **Flaky loads.** During the live check, Flow's pages twice timed out on load (`Page.goto`
  30 s) and `scene list` once returned no scenes, while plain HTTP to flow.google.com answered
  in 0.6 s. A re-run a few minutes later worked.
- Done in the CLI: `aistudio flow frame save <media-id> [--at S] [-o file]`.

### Flow project reads that came back empty (2026-10-29, free)

- **Cause.** `flow media` and `flow download` sometimes saw 0 media in a full project. The
  page's `Zzl0ze` reply was HTTP 200, but Chrome could not hand over its body: `response.text()`
  raised "Protocol error (Network.getResponseBody): No data found for resource with given
  identifier", and the capture stored an empty text. In one probe, 3 of 5 opens of the same
  43-media project lost the body; the others read all of it (~91 KB).
- **Fix.** When the captured body is empty, `FlowPage.contents` sends `Zzl0ze` itself with the
  page's own request body, `["projects/<id>",null,null,null,[1]]`, through `batch_rpc`.

### Flow Tools discovery (2026-10-31, free, read-only)

Probes only opened pages. They created, saved and ran nothing, and no request matching
`StreamChat|generate|batchAsync` was attempted while that guard ran. **Not measured:** creating or
editing a Tool, and running one. Everything about those two below comes from reading Flow's code.

- **What a Tool is.** Flow calls Tools "applets". A Tool is a small React/TypeScript project (7–12
  files seen: `App.tsx`, components, `index.html`, CSS) that Flow's agent writes from a description.
- **Plans and limits (Google's help page).** Building needs Google AI Plus, Pro or Ultra; anyone can
  use existing Tools. Creating costs no credits but has a daily limit (no number given), and the
  create page says "Creating tools does not currently cost credits." Media a Tool generates uses
  credits and goes to the open project. Web and PC only.
- **Routes.** `/project/<id>/tools`, `/project/<id>/create-tool`, `/project/<id>/tool/<applet id>`
  (also opens `community-<uuid>` ids), and `/shared/tool/<share id>`.
- **Listing: `tRARke`.** Loaded by every project page. Payload `[0]` holds your Tools, community
  Tools and first-party Tools together (70 rows on this account). Each row:
  `[0]` id, `[2]` name, `[3]` description, `[5]` version id, `[11]` `applets/<id>`, `[12]` kind
  (1 yours, 2 first-party, 3 community), `[15]` icon, `[17]` author, `[20]` a count, likely uses,
  `[22]` tags, `[25]`/`[26]` version strings.
- **Source: `ZLaYcd`.** Request `["applets/<id>/versions/<version id>"]`. Reply: `[0]` applet and
  version, `[1]` the agent's `<changes><change><file>…` XML, `[3]` files as `[path, mime, text]`,
  `[4]` model notes (for example "Nano Banana 2" upgraded to 2.1). It worked for your own Tools and
  for community Tools (a 97 KB reply, whose body Chrome can drop, as with `Zzl0ze`).
- **Other calls, matched from the client code, not sent.** `J0KDW` reads
  `sharedApplets/<id>`; `sd0GXe` updates a Tool with a field mask (`display_name`, `description`);
  `VVrfbf` copies; `CSvxid` forks a shared Tool; `eDee9c` favorites; `TsaPHc` unfavorites;
  `ipGN1` removes a saved shared Tool; `NpB2cd` submits for review. Mutation keys: `COPY_APPLET`,
  `DELETE_APPLET`, `FORK_SHARED_APPLET`, `MUTATE_APPLET`, `SHARE_APPLET`, `SUBMIT_APPLET_REVIEW`.
- **Building goes through a separate agent.** `AppletAgentBidiStreamClient` on
  `/v1/flowAppletAgent/streamAppletAgentChat/channel`, not `StreamChat`. The Tool page's box reads
  "Describe how you want to edit this tool". Its messages, and whether it needs reCAPTCHA, are
  unknown. The scan found no call that saves file contents directly, so code appears to change only
  through this agent; the scan was not exhaustive.
- **Running.** `flow-applet-compiler/shim.html` and `flow-applet-runner/shim.html` load in iframes on
  throwaway `*.scf.usercontent.goog` hosts. esbuild-wasm 0.27.3 compiles in the browser. npm
  packages resolve through esm.sh, jsDelivr or unpkg, with Tailwind from jsDelivr.
- **`flow-sdk`.** Its source sits in Flow's JavaScript as a string, ending
  `export const Flow = FLOW;`, and reaches the iframe through an import map. The whole API:
  - `Flow.generate`: `image`, `video`, `videoExperimental`, `text`
  - `Flow.media`: `select`, `selectMultiple`, `onDrop`, `registerDropTarget`
  - `Flow.save`, `Flow.upload`, `Flow.download`
  - `Flow.camera`: `capture`, `stream`; `Flow.microphone`: `record`
  - `Flow.storage`: `getItem`, `setItem`, `removeItem`, `clear`, `keys`
  - Seen in use: `Flow.generate.image({prompt, modelDisplayName, referenceImageMediaIds,
    aspectRatio})`, read as `{base64, mimeType}`, and `Flow.generate.video({prompt,
    modelDisplayName, aspectRatio, durationSeconds})`, read as `{mediaId, base64, mimeType}`.
    Video also takes `firstFrameImageMediaId`, `lastFrameImageMediaId`, `sourceVideoMediaId`.
- **No quote in a Tool.** The code calls `Flow.generate.*` directly. The page only warns: "Running
  this Tool could consume your AI credits." No per-run confirmation was found in the code, but this
  was not tested, and the price of `Flow.generate.text` is unknown.
- **Tools have no input schema.** A Tool's inputs are its own UI, so there is no general way to
  call one with arguments.
- **Sharing.** Anyone with the link can see the Tool's code. A link keeps the version it was made
  from. Google's page gives deleting the Tool as the only way to stop sharing.
- **Reading a template's code copies it.** Reading a kind-2 Tool with `ZLaYcd` adds "Remix of <name>"
  to the account as a new kind-1 Tool. A direct `batch_rpc` read did it (Video Resizer, 12:34:06),
  and so did opening the Tool's page (Character X-Ray, Style Writer), because the page sends the
  same read. Reading community and your own Tools added nothing. `tRARke` copies nothing. So
  `flow tool get` and `export` refuse templates without `--allow-remix`, and `edit` refuses them.
- **Building (live, 2026-10-31).** `/create-tool` uses the same `flow-rich-text-editor .ProseMirror`
  box and "Start generation" button as a project. Submitting moves the page to
  `/tool/<id>?mode=EDIT` within seconds and sends `FlowAppletAgentService/RunAppletAgentSse`
  (a `fetch`, reply `application/json`, HTTP 200, 108 KB).
  - The reply is a batchexecute-style stream of `wrb.fr` entries with a null rpcid. Early entries
    are `[tool_id, …, [name, null, null, description], …, session id]`; later ones carry the
    agent's text; the last carries the files, the version id and the icon.
  - A "Stop" button shows from about 10 s until the agent ends. A good build took 85 s of Stop. The
    page text stayed unchanged for 50 s of that, so wait on the button, never on quiet text.
  - The Tool has no row in `tRARke` and no saved version until the agent finishes. Pressing "Done"
    returns to the project, and the Tool is then listed. A Tool with no finished build ends up as
    "App not found".
  - Three runs from a minimized automated Chrome: one was reloaded at 50 s and saved nothing, one
    showed "Something went wrong. Please try again." after about 30 s with no Stop seen and saved
    nothing (cause unknown, its reply was not captured), and one built and saved. So automated
    Chrome is not refused outright.

Live CLI check (2026-10-31, default profile): `flow tool get|export` on the template Grid Architect
was refused and the own-tool count stayed at 6. `flow tool edit` on one of the user's Tools changed
its SVG export name in 134 s (a new version, only App.tsx changed). `flow tool create` built a
small calculator Tool in 88 s. Two earlier `create` runs failed while the project page was
loading (Playwright's 30 s `load` timeout) and never reached the agent. A free `flow tool list`
opened the same page right after.

Using a Tool (live, 2026-10-31, default profile). The Tool page never fires `load` (the Tool's
frame keeps loading), so it is opened with `wait_until="commit"`. The Tool runs in a
`blob:` frame on `*.scf.usercontent.goog`, compiled in the browser by esbuild from a shim frame
(`flow-applet-compiler/shim.html`); its controls are ordinary DOM inputs and buttons reachable
from Playwright. Headless Chrome renders it in under 10 s; a minimized window still showed a blank
area after 25 s. `Flow.download` reaches Chrome as an ordinary download event with the Tool's
file name. React inputs take a value through the native value setter plus `input`/`change`
events; `set_input_files` works on the Tool's file input. Runs: an image-to-chart Tool (upload,
3 settings, language, PNG/SVG/Markdown) saved 3 files in 61 s; a calculator Tool (4 numbers,
Export) saved its result. The chart Tool draws a transparent background as black (#010101).

Long AI steps in a Tool (live, 2026-10-31, an ad-campaign Tool built with `flow tool create`):
- A step's settle (screen text unchanged for 1.2 s) returns while the Tool still works: the
  screen sat on "Rendering video..." for about 3 minutes. Hence wait steps: `@LABEL` polls until
  that control is there and enabled, `?TEXT` until the screen shows the text, every 2 s up to
  `--step-timeout`. Tools that disable their button while a step runs, or show a count such as
  "4 / 4", are easy to wait on.
- Control numbers shift after an upload (an "Upload photo" button became "Change photo" and a
  file input moved): labels are safer than numbers in a step list.
- `Flow.generate.image` inside a Tool cost 0 credits (8 images, balance unchanged). Three
  `Flow.generate.video` calls with "Veo 3.1 - Lite", 8 s, 9:16 cost 30 (1,038 → 1,008). Two calls
  with first and last frames ran as `veo_3_1_interpolation_lite`. The third, whose last frame was
  an image the Tool had drawn and sent with `Flow.upload`, ran as `veo_3_1_i2v_lite` (first frame
  only), so a last frame is not guaranteed.
- A Tool that joins clips by recording playback (canvas `captureStream` plus `MediaRecorder`)
  produced an MP4 with Opus audio and no duration in its header (players read 820,948 s), and
  missed the 2 s still at the end. Joining the clips outside the Tool (ffmpeg concat) is reliable.

Remix of Video Resizer (live, 2026-10-31): no file input; it takes a video from `Flow.media.select`
or a drop (`dataTransfer.files`). A synthetic dragenter/dragover/drop with a `DataTransfer` holding a
`File`, dispatched in the Tool's frame, loads it. Export re-encodes in the browser and calls
`Flow.save`, which adds the video to the project (no browser download); the new media id appears in
the project list (`Zzl0ze`) and downloads with `media_details`. The 1280×720, 8 s sample came back
1280×2274 (9:16), 8 s, H.264 with audio, in 48 s total in headless Chrome.


### Flow character voices and body mode (2026-11-02, free, live)

- **Body mode timing.** A character page shows its prompt editor before the character has loaded,
  and Flow ignores a "Create body" click made then: three runs of the old `open_body` failed at
  once, while a click 3 s or 6 s later switched to body mode within 250 ms. The click sends
  nothing, so `open_body` now clicks again (up to 8 times, 1.5 s apart) until the "Ingredient"
  button shows. A body made this way on Nano Banana 2.1 cost 0 credits (1,050 → 1,050).
- **The voice control.** The character page has `.voice-selector-empty-btn` ("Select a voice")
  without a voice and `.voice-card-start-btn` (the voice's name and style) with one, plus "Play
  preview" and "Remove". Either button opens the "Select a voice" dialog: a project picker, a
  "Search assets" box, a listbox "Asset list" (the project's custom voices first, then 30 presets,
  each "Name Gender, style, pitch"), a "Sample dialogue" box, a "Customize performance" box and
  "Add to character". The earlier note that choosing a voice sent nothing no longer holds.
- **Picking a voice** (clicking an option) closes the dialog and sends `rzMKMb`
  `[[project_id, character_id, None, [1, None, [None, [[None, ref]]]]],
  [["entity_info.character_info.audio_references"]]]`. `ref` is the preset's lower-case name
  (`"laomedeia"`) or a custom voice's audio media id. The reply is the character record, with the
  voice at `[0][3][2][1][0][1]`. "Remove" sends the same mask with `[1, None, []]`. The call works
  from `batch_rpc` without the dialog, and the project list (`Zzl0ze[5]`) holds the same field.
- **Custom voices.** Typing in "Customize performance" adds a "Voice name" box (default
  "<Preset> custom"), "Reset" and "Save new voice". Save sends `no0P6`
  `[[[sample text, [[preset, name]], "gemini_v4s_tts_flow", style, 2]], [None, 22, …, project_id,
  …, [<reCAPTCHA token>]]]`; about 30 s later the reply is the new audio media
  `[[[media_id, project_id, workflow_id, …, [[…, sample, style, director's notes,
  "models/gemini-v4s-tts-flow", [[preset, name]]]]]], …]`. The page then sends `lt8g5`
  (`media.media_metadata.visibility` = 1) and `mYWVGd` (the workflow's `metadata.display_name`).
  The voice does not attach itself: picking it in the list does. Credits stayed at 1,050.
  In `Zzl0ze[2]` the audio record keeps its details at `[10][0]`: `[None x6, sample, style,
  notes, model, "audio/wav", [[preset, name]]]`; its workflow (`Zzl0ze[1]`) carries the name.
- **The sample needs the page.** `no0P6` carries a reCAPTCHA token, so aistudio drives the dialog
  for a new voice and sends only the attach (`rzMKMb`) itself.
- **Test leftovers in the "aistudio" project:** custom voices "Mila voice" (`d14e0551`, given to
  Mila Vance) and "Paper boat voice" (`c876bc12`, made by the CLI's first `--style` run; Paper
  boat's voice was then removed again).

### Flow image runs: a second "Settings" button and late replies (2026-11-02, free, live)

- **Two "Settings" buttons.** The project page's top bar gained an icon button named "Settings"
  (tooltip "View settings": view mode, grid size, sound on hover, tile details). It comes before
  the prompt box's "Settings" (class `agent-action-button`), which still opens "Agent settings"
  (Confirm before generating, image and video defaults, Save). Pressing the first one made every
  `flow image`/`flow video` run wait 30 s for "Image generation default model" and fail with
  "the page did not show what aistudio expected in time". aistudio now presses the last one.
- **A free image's result can come after the agent's first reply.** One run's agent ended a
  StreamChat reply with "I will generate 1 image…" and sent the generation later; the 10 s
  grace after a reply without a quote ran out, and the run said "replied without a quote …
  nothing was spent" while Flow made the image. In other runs one reply held everything. With a
  character attached, a reply ended after the 90 s limit (the image existed about 75 s in), and
  the run timed out. Image runs (free models only) now wait up to 240 s for the generation, and
  a reply without one is reported as "may still be generating", never as nothing made.

### Flow grid tiles and lost free-image replies (2026-11-02, free, live)

- **The tile caption is a button now.** A media tile's title sits inside
  `<button class="footer-left" aria-label="<title>">` (in `flow-tile-hover-footer`). aistudio
  found a tile's own "More options" by taking the caption's nearest ancestor holding any labelled
  button, which is now that footer, so every `--ingredient` attach failed with "button 'More
  options' not found". It now takes the nearest ancestor that holds a "More options" button
  (the `flow-image-tile`, whose buttons are Favorite, Reuse prompt, More options).
- **A finished free image whose reply never arrived.** A Nano Banana 2.1 run with Mila Vance and
  two ingredients timed out after 240 s: the page showed "I've generated the image…" and the
  image (`2bd26916`) was in the project, but no StreamChat reply carrying it was read. The same
  run with one ingredient read its single reply about 120 s after sending. Chrome can drop a
  reply body (see "Flow project reads that came back empty"), which looks the same. Image runs
  now read the project before sending; when no reply shows the generation by the deadline,
  aistudio reads the project again (up to 3 times) and takes the new, finished images created
  since the send, with a warning that the model, aspect and attachments were not checked. While
  any new image is still running, the run stays a TIMEOUT.
- **A start frame and a character do not mix.** `flow video --start-frame <image> --character
  <name>` got no quote: the agent said its first-frame tool (`generate_video_with_first_frame`)
  takes one start image and no character, and asked whether to use reference-to-video instead.
  `--start-frame` alone and `--ingredient <same image> --character <name>` were both quoted at
  10 credits (Veo 3.1 Lite, 8 s, 9:16). The start-frame plan says "using Veo 3.1 - Lite from your
  start frame image", which the plan parser read as the model name; it now stops at "from",
  "for" and "to" as well.

### Paid Flow clips on a busy day (2026-11-02, Veo 3.1 Lite, 0 credits charged)

- **An approved clip can fail with no charge.** One approved 10-credit clip (ingredient plus
  character) showed "Failed – Something went wrong" in the chat, and the agent added that it was
  "waiting in the queue due to high demand". The media never appeared in the project and credits
  stayed at 1050. aistudio followed it until `--timeout` (20 minutes) and reported
  `credits_spent: 10`, the quote. A timeout now reads the credits again and reports what was
  charged (`credits_spent`, `credits_left`), with a warning when nothing was. The failed job's
  status code is still unknown (its record was gone), so the follow still waits until the deadline.
- **A lost quote.** On the retry, the page showed the agent's "…costing 10 credits?" with Approve
  and Reject, but aistudio read no permission request (the reply body did not arrive) and said
  "replied without a quote". It did not press Reject, so the request stayed waiting in Flow (it
  was rejected by hand afterwards). Now any reply without a quote is followed by Reject, and an
  empty reply body is reported as "Flow's reply never reached aistudio"; nothing is spent, and
  re-running is safe.
- **A reply to the last Reject.** One paid run read "I've cancelled that video generation. Are
  there any changes…", the agent's answer to the previous run's Reject, instead of a quote.
  Nothing was spent; the next run was quoted normally.
- **Root cause of the lost and wrong replies.** Two things, seen with a traced quote-only run:
  (1) the StreamChat reply body reached aistudio empty (`bytes=0`) on 3 of 4 runs while the page
  showed the full quote; aistudio now fetches chat replies itself (`route.fetch`, no timeout) and
  fulfils the page with the same response, so the body cannot be lost (real-Chrome test). (2)
  Flow's agent remembers rejected requests across sessions: after several quote-only runs (each
  ends in Reject) it answered "I notice you've cancelled the permission request for generating
  this video multiple times… I'm holding off". Every instruction now says "This is a new
  request: earlier cancelled requests do not apply, so ask for permission as usual."; the next
  run was quoted normally.
- **The reply to a Reject.** Pressing Reject sends a StreamChat request; its reply ("I've
  cancelled the video generation…") finished about 24 s later (traced). aistudio closed the
  browser right after pressing, and every run that came next got that reply instead of its
  quote ("I've cancelled the generation since permission was denied…"). `reject()` now waits up
  to 60 s for the reply to each Reject it pressed.
- **What "Failed" was.** Traced on the retry of the phone clip (Mila Vance plus a keyframe of her
  holding the AptusFit phone): the job's `jwpduf` poll went from status 2 to
  `[4, [3, "PUBLIC_ERROR_PROMINENT_PEOPLE_FILTER_FAILED"], [reason]]` about a minute in, and the
  credits went 1040 → 1030 (reserved at Approve) → 1040 (returned). The agent's chat text still
  said "waiting in the queue due to high demand", which is not the reason. Status 4 now ends the
  follow at once: `flow video|extend|edit` fail with `GENERATION_FAILED`, Flow's reason in words,
  and the measured charge. The same character's squat clip passed the filter; the face in a close,
  front-facing keyframe seems to be what trips it.
- **A failure aistudio could not tie to a poll.** A third phone-clip run (character plus the gym
  plate and the phone image, medium-wide) failed the same way and was refunded, but aistudio kept
  waiting: no status-4 record it could link to the job arrived (after a reload the page polls no
  failed jobs at all). The chat's "Failed – Something went wrong" card is a `flow-error-tile`;
  `approve_and_follow` now counts those before Approve and ends the follow when a new one shows
  (`GENERATION_FAILED`, reason `FLOW_SHOWED_FAILED`). This only ends a wait; it never approves.
- **Too many references.** Veo 3.1 Lite with a character plus two ingredients (the gym plate and
  the phone image) failed at once with status 4, `INVALID_ARGUMENT`, refunded; the earlier
  unexplained phone-clip failure had the same inputs. One ingredient plus the character was made
  (10 credits). A shot with the face out of frame (hands holding the phone, the line spoken
  off-screen) passed the filter for real or famous people that blocked the face-to-camera
  versions.

### Flow Music (flowmusic.app) discovery (2026-11-07)

Free probes blocked every write inside the page. One user-approved instrumental song was made
from the Compose panel. The scratch scripts were not kept.

- **Site and account.** Google Flow Music is `https://www.flowmusic.app`, separate from Google
  Flow, with its own credits (10,620 here: a 10,000 monthly refill plus 30 a day). The aistudio
  Chrome profile was signed out at first. "Log in" → "Continue with Google" signed straight into
  the existing account ("PLUS" via Google One), with no consent or terms screen.
- **API.** JSON under `/__api` (a Next.js app on Supabase auth). Every call carries
  `Authorization: Bearer <access_token>`, taken from the `sb-sb-auth-token.0/.1` cookies
  (chunked, `base64-` + base64url JSON with `access_token`, `refresh_token`, `expires_at`; about
  an hour). Cookies alone get 401. There is no reCAPTCHA, so aistudio makes the calls from the
  page itself (`Ui.music_api`).
- **Reads.** `GET /billing/credits` → `{"data": {"tokens_remaining", "credits_remaining"},
  "add_token_transactions": [...]}`; `GET /models` → Lyria 3.5 (the default) and Lyria 3 Pro
  ("Legacy"); `GET /clips/auth-user?filter=generations`, `GET /conversations`.
- **Compose → `POST /producer/tool-call`.** The body is `{"part": {"tool_name":
  "audio__create_song", "args": {sound_prompt, lyrics_id, title, seed, image_id},
  "part_kind": "tool-call", "tool_call_id": <uuid4>}, "client_context": {song_queue,
  selected_model, lyrics_id_map, ghostwriter_version: "standard", client_platform: "web", …}}`.
  - BPM is appended to the sound prompt (`", 92 bpm"`). Length is a last lyrics line
    `[End - m:ss]`; an instrumental with a length sends `[Instrumental]\n[End - 3:00]`. An
    instrumental without one sends `lyrics_id: ""` (the clip's lyrics read `[Instrumental]`).
  - **`lyrics_id` must be `uuid5(NAMESPACE, text)`** with the namespace
    `b8f9e3a1-7c2d-4f5e-9a8b-1c3d5e7f9a2b` (the site's `lyricsIdFromLyricsText`). It matched
    all three ids captured. A random id failed the job.
  - The chat box instead sends `POST /conversation` (`parts: [{content, part_kind:
    "user-prompt"}]`, `model_name: "producer:standard"`), where the "Producer" agent decides
    what to make.
- **Reply.** `{"job_id"}`, then `GET /messages/<job_id>/stream?last_id=0` (server-sent events):
  `begin`, `conversation_id` (`{"id"}`: the session, `/session/<id>`), `message` (the
  tool-call), `: ping`, `message` with a `tool-return` whose `content` is `{"status":
  "success", "clip_id", "title", "estimated_time": 35.0, …}`, then `final`. The stream ended
  20 s after Generate.
- **Clip.** `POST /clips {"clip_ids": [id]}` → `{"clips": {id: {duration: {status:
  "completed", value: "176.93…"}, lyrics, audio_url, wav_url, image_url, privacy:
  "unlisted", …}}}`. `audio_url` is
  `https://storage.googleapis.com/producer-app-public/clips/<id>.m4a` (audio/mp4, 2.6 MB for
  177 s) and `wav_url` the same `.wav` (34 MB). Both are public: a GET with no cookies works.
- **Cost.** One instrumental song on Lyria 3.5, default length (177 s): **5 credits**
  (10,620 → 10,615; tokens 127,440 → 127,380). Flow Music shows no price before Generate.
- **Failures.** Two runs started from aistudio failed within a second with the stream event
  `error` `{"type": "tool_call_failure", "message": "Error while streaming parts"}`. Nothing
  was spent and no clip was made. The first used a random `lyrics_id`. The second had the
  right id, and its body matched Compose's own except for the player queue, but it was sent
  3 s after the page load. On load the page sends `POST /auth/google/save` twice (replies at
  3.4 s and 4.4 s), which hands the Google sign-in to the server. aistudio now waits for that
  reply first. A paid run from aistudio has not been made since that change.

### Flow Music library: list, get, download (2026-11-07)

Free, read-only runs only (page loads and GETs/lookups the Songs page makes itself). The account
holds one song, so paging, other statuses and the model field are not seen live.

- **Songs page** (`/library/my-songs`) loads, among other calls, `GET /__api/clips/auth-user?
  limit=20&offset=0&filter=generations&include_disliked=false` →
  `{"clips": [<record>, ...]}` (no total or next-page field). `offset=20` on a one-song account
  gave `{"clips": []}`; aistudio pages by offset until a page adds no new id. Other calls it
  makes: `/conversations?limit=30&offset=0` (sessions), `/projects`, `/spaces/get`,
  `/music-videos/get`, playlists, `POST /clips`.
- **Song record** (the same shape in the list and in `POST /clips {"clip_ids": [id]}` →
  `{"clips": {id: <record>}}`): `id`, `title`, `created_at`, `deleted_at` (null), `duration`
  (`{"status": "completed", "value": "176.93…"}`), `lyrics` (`{"status": "completed", "value":
  {"id", "text"}}`; an instrumental's text is `[Instrumental]`), `operation` (`op_type`
  `audio__create_song`, `conversation_id`, `sound_prompt`, `title`, `seed`, `lyrics_id`),
  `audio_url` / `wav_url` / `image_url`, `privacy`, `is_favorite`, `play_count`, `has_vocals`
  and more. So the list already carries the prompt and the lyrics: `flow music get` needs no
  other call.
- **Not seen:** a model name anywhere in the record (aistudio reads `operation.model` if it ever
  appears and otherwise reports `null`), and the `status` values of a song that is running or
  failed. aistudio calls a song `done` when `duration.status` is `completed` and `audio_url` is
  set, `failed` when `duration` or `lyrics` has a status naming a failure or error, and
  `in_progress` otherwise: a guess to confirm the first time a run is caught mid-way.
- **Lookup by id.** `POST /clips` with an unknown valid UUID answers 200
  `{"clips": {id: null}}`; a string that is not a UUID answers 422. It is a lookup (the page
  sends it on load), not a write, and it works for any song id the server returns, so `download`
  does not depend on the paged list. Whether it also returns another user's public song was not
  tried.
- **Download** is the existing free path: `audio_url` (`.m4a`, 2.65 MB for 177 s) and `wav_url`
  (`.wav`, 34.0 MB, RIFF PCM 16-bit stereo 48 kHz) from the public bucket, no cookies. Both were
  fetched and identified by their headers.
- **Command shape.** `flow music` became a click group so `list`, `get` and `download` sit
  beside the old `flow music PROMPT`; any first word that is not a subcommand goes to
  `generate`, so existing calls keep working, and a prompt that is exactly `list`, `get` or
  `download` needs `flow music generate`.

### Flow character body slots: why a body never showed (2026-11-07, free probes)

- **Report.** `flow character body` on "Luna Starham" (`5e870776`) said `done` and saved image
  `68d6ad35` (0 credits), but Flow's character page showed no body.
- **Slots.** A character record's `[3][2][0]` holds one `[workflow_id]` per image slot: index 0
  is the portrait, index 1 the body (Flow's JS: `h1("portrait") = 0`, `h1("body") = 1`). Each
  slot's workflow keeps that slot's versions, and its `metadata.primary_media_id` is the one
  shown. Luna had only `[["0cde650e"]]`, and `68d6ad35` sat in `0cde650e`, the portrait's
  workflow. So the image became a new **portrait** version, not a body.
- **Where the slot goes on the wire.** The page builds the `ogiZ0b` destination from the active
  slot. For a slot that has a workflow it names that workflow (args `[1][0][5][4]`). For an empty
  slot it ends the args with `[<client UUID>, null, [character_id, [slot]]]`. Two blocked Starts
  (the request was stopped inside the page, so nothing was generated) showed both: one ended in
  `["…", null, ["5e870776…", [1]]]` (the body), and the other named `0cde650e` (the portrait).
- **Why the slot was wrong.** The old `open_body` waited for an "Ingredient" button. Once the
  portrait has an image, that button shows in both slots, so it does not prove body mode, and
  the page can be back on the portrait slot when Start is pressed. The active slot is the chip
  `flow-slot-chip-button button.chip-button-active`. The chips read "Portrait" and "Create
  body" while the body slot is empty, and "Portrait" and "Body" once it has an image, so
  aistudio matches either body label.
- **Fix.** `open_body` waits for the active "Create body" chip, and `start_body` checks it again
  after typing. During Start, aistudio holds back (Playwright route, HTTP 409 to the page) any
  `ogiZ0b` that does not write to the body slot, and any `ogiZ0b` or `mYWVGd` that names the
  portrait's workflow. After the image, aistudio re-reads the character (up to 3 reads, 3 s
  apart). The run is `done` only when slot 1 has a workflow, that workflow is not the
  portrait's, and it holds the new image.
- **Existing image as the body.** "Add from project" in body mode is `Sc7aEb` with
  `[None, None, [character_id, [1]]]` (the portrait uses `[0]`). It copies the image into a new
  workflow in that slot, for free. `flow character body <id> --media <media_id>` sends it.
- **Portrait version moved.** After the first blocked Start, Luna's portrait workflow
  `0cde650e` had `metadata.primary_media_id` = `68d6ad35` (updated at epoch 1794065575), and
  the character's image field followed. The page itself sent that write; which call it was, the
  probe did not record. Setting it back is `mYWVGd`
  `[[workflow_id, None, None, [None, None, None, None, media_id], project_id],
  [["metadata.primary_media_id"]]]` (Flow's `set_primary_media_id`). This is why a body run now
  also holds back `mYWVGd` calls that name the portrait's workflow.
- **Luna repaired (user-approved, free).** The portrait was set back to `2b0d0fb0` with that
  `mYWVGd`. Then `flow character body 5e870776 --media 68d6ad35` sent `Sc7aEb` with slot 1,
  which made copy `f1753591` in new workflow `d122ba05`. The record now reads
  `[[["0cde650e"], ["d122ba05"]], …]`, and the page shows the head portrait under "Portrait"
  and the full body under "Body". The fixed generate path (`ogiZ0b` into the body slot) has not
  run live yet.

### Flow's chat moved to a WebChannel; the quote is read from the page (2026-11-11, no credits spent)

- **Report.** Profile `second`, `flow video -m omni-1.2-flash --duration 6 --count 1 --aspect
  16:9 --max-credits 18` with two ingredients. It worked at 01:45; from about 04:00 every run (4)
  failed with `TIMEOUT`: "Flow's agent had not finished replying when aistudio stopped
  waiting: Generating the Video arrow_forward_ios I'll generate 1 6-second video using Omni 1.2
  Flash in 16:9 aspect ratio based on your prompt and attached reference images. Would you like
  me to kick off this 1 video generation, costing 18 credits? check Approve check Always approve
  in project close Reject". Nothing was approved, charged or made.
- **Root cause (traced with `-vv`, free quote-only run, credits unchanged at 1014).** The chat
  **moved to a Google WebChannel**: there is no `FlowCreationAgentService/StreamChat` request any
  more. The page sends its messages as POSTs to
  `aisandbox-pa-webchannel.clients6.google.com/v1/flowCreationAgent/streamCreationAgentChat/channel`
  (resource type `xhr`), first a 7-byte one (`count=0`, the opening) and then, right after the
  message was sent, one of 4668 bytes that carries the prompt and the attachments. Flow's reply
  comes down the same long-lived channel and never ends. aistudio waited for a StreamChat
  response that no longer exists, so `answered` stayed false and the run said "had not finished
  replying", while the page showed the card. (The earlier guess, a StreamChat reply held open
  until the card is answered, was wrong; the page and its options were fine.)
- **The channel's body.** The WebChannel form is `count=1&ofs=N&req0___data__=<url-encoded
  JSON>`. The JSON's inner layout is **not confirmed** (it may be the old StreamChat message
  `[session, [[[[prompt]]], media, None, characters], …]`, possibly inside a string). aistudio
  reads it two ways: the old slots, and plain text, where each attached media and character id
  must appear verbatim and in the order attached. An id not found is reported as not sent, so
  the run is refused (`PLAN_MISMATCH`). With no attachments the body is not checked for extras.
  The channel's reply is never routed or read: routing a never-ending reply would stall the page,
  and the structured quote it carries cannot be read before the channel closes, so the page is
  the way to read the quote.
- **The card (all read from the page, live).** The newest agent message ends with the question
  and the options; the permission card shows "check Approve", "check Always approve in project",
  "close Reject". "Always approve" became "Always approve in project". The options are
  `role=radio`, with accessible names "Approve", "Always approve in project" and "Reject" (read
  with `-vv`): the exact lookup was right, and the lookup now also takes one lower-case icon word
  before the label (`^(?:[a-z_]+\s+)?Approve$`) in case a name starts with its icon, as other
  Flow controls do (see "Create body"). "Always approve in project" never matches. aistudio never
  presses it: it would approve every later request in the project with no quote.
- **Fix.** `submit_for_quote` reads the quote from the page when no structured reply was read,
  with these guards (`FlowPage._quote_on_page`, each logged with `-vv`):
  - a chat message was sent in this run: a StreamChat request (the old path) or a WebChannel
    POST that carries a message (not the opening `count=0`). The page's requests are logged as
    they leave, so this holds while the reply is open;
  - the chat holds more Approve options than before the message was sent, and exactly one is
    enabled, the newest (what `approve_and_follow` needs);
  - the newest `.agent-message-content` holds exactly one sentence of Flow's shape, "kick off
    this N video|image generation(s), costing C credits", and the newest permission card shows
    the same credits. The prompt box, the user's bubble and older messages are never read;
  - the card must stay up for 8 s with no structured reply read, because a StreamChat reply that
    ends normally brings the structured request first;
  - the attached media and character ids are found in the chat request's body as above.

  The result is the same `Quote`, so kind, count, model, length, `--max-credits`, the
  attachments and the cost re-read just before Approve all still run. The result gets
  `"quote_source": "page"` and a warning. A structured StreamChat reply, if one ever arrives,
  wins.
- **Following the job does not use the chat.** After Approve, `_follow` polls `jwpduf`, `as29s`
  and `bOKtO` (batchexecute calls that end at once) and the chat's "Failed" cards. **Known cost:**
  `reject()` still waits up to 60 s per Reject for a StreamChat reply, which cannot arrive on the
  channel, so each rejected request adds up to a minute.
- **What `-vv` shows** (loggers `aistudio._flow.page` and `aistudio._browser.ui`): every guard
  with PASS or FAIL and what it saw, the option controls by role and label, every request of the
  chat window (the channel's POSTs with their decoded, token-shortened bodies, every other POST
  by host and path, websockets), route fetches and response events. No query string or token is
  logged.
- **Still to check live.** An approved run through the channel: that the verbatim ids check
  passes with two ingredients (the first quote-only check had its other guards passing), and
  that the follow finds the job as before.

### Omni Extend: Flow's current Extend (2026-11-11, free exploration, no credits spent)

- **Report.** `flow extend` failed with "Flow offered no Extend for this clip" for an Omni 1.2
  Flash clip and for a Veo 3.1 Fast clip. Cause: the Add clip menu item now reads just "Extend",
  and aistudio's reader wanted "Extend (<model>)".
- **Where it is.** The clip's editor (`/project/<id>/edit/<workflow>`) is the Scenebuilder: a
  timeline, "Done editing scene" at the top, a prompt box ("Describe how to edit this video…" =
  Omni edit). The "+" at the clip's tail is the button "Add clip". It opens a menu with two
  items: "Add clip" (opens "Select media": appends an existing project clip) and "Extend"
  (`keyboard_double_arrow_right Extend`, no model in the name). The same two items showed on a
  middle clip of a 3-clip scene (`/scene/<id>`), on an Omni clip (8 s) and on a Veo 3.1 Fast clip
  (8 s, first/last-frame): Extend is not limited to Omni clips.
- **The Extend box.** Choosing Extend puts a grey "Extend" block after the clip on the timeline
  and changes the prompt box: placeholder "What happens next?", a length chip (button
  `Settings trigger`, text `4s`; `3s` on the Veo clip), a model chip (`pen_magic Omni 1.2 Flash`;
  no picker, same for Veo and Omni sources), a chip "Extend ×" (button "Exit extend mode") and
  "Start generation". The model is not chosen by the person.
- **The quote.** The length chip opens a pop-up (`.settings-content-overlay`, a CDK overlay):
  "Extend Length", the value ("4 Sec"), a slider (`input[type=range]`, aria-label "Extend Length",
  min 3, max 10, step 1), and Flow's own cost line "Generating will use <a
  class=credit-cost-link>12 credits</a>". Keys on the slider (Home, ArrowRight) change it and the
  cost live: 3 s = 9, 4 s = 12, 5 s = 15, 6 s = 18, 7 s = 21, 10 s = 30 credits, so **3 credits a
  second**, for both the Omni and the Veo source. Escape closes the pop-up.
- **What was not seen.** Start was never pressed (a free exploration; the auto-mode classifier
  refused a guarded Start, and nothing was retried). So the following is unconfirmed: whether
  Start asks a permission card or the rights question, which RPC it sends (the old Extend sent
  `fZytfe`), and how long the clip is in the end. `FlowPage.extend_omni` therefore (1) re-reads
  length and cost just before Start and stops if they differ, (2) never clicks "I agree", (3)
  waits 8 s for an `fZytfe` start reply and otherwise follows media created after Start that
  were not in the project before.
- **Old path.** A clip whose menu reads "Extend (Veo 3.1 - Lite)" is still handled as before
  (direct spend, 10 credits from the table). No such clip was seen today.
- **Jump to.** Not found. The clip editor's menus show no "Jump to": the "⋮" menu has only
  Download project, help and about items; the Add clip menu has Add clip and Extend; a
  right-click on a timeline clip offers Copy, Paste, Save to Project, Download, Delete. The
  project page shows no Scenebuilder entry besides "Scenes". So there is no `flow jump-to`.
- **Old extensions.** In a scene made by the old Extend, an extension clip shows a "Redo Extend"
  button.

## Reading one saved prompt: `GetPrompt` (2026-11)

Found by probing the guessed name with the `ListPrompts` id; read-only, plain HTTP, no BotGuard
token. Six chats and one Veo prompt were read. No fixture is committed (the replies hold the
account's own prompt text and, for chats with images, megabytes of base64). The unit tests use
made-up bodies of the same shape (`prompt_wire` in `tests/conftest.py`).

- **Request:** `["prompts/<id>"]`. An unknown id answers a gRPC `NOT_FOUND` ("Requested entity
  was not found.").
- **Response:** one prompt row, the same row `ListPrompts` returns, now with its body:

  | index | field |
  |---|---|
  | 0 | `"prompts/<id>"` |
  | 3 | run settings: `[2]` model, `[3]` temperature, `[4]` top-p, `[5]` top-k, `[6]` max output tokens, `[7]` safety `[[, , category, threshold], ...]`, `[15]` response modalities |
  | 4 | metadata as in `ListPrompts` (`[0]` title, `[4][0]` modified `[seconds, nanos]`) |
  | 12 | system instruction message `[text]`; `[]` when none |
  | 13 | chat body `[chunks, pending inputs]` |
  | 16 | Veo body `[prompt text, , [mime, base64 image], , ...]` |

  The indexes follow the page's own protobuf classes (field number = index + 1: model 4 = run
  settings, 13 = system instruction, 14 = chunked prompt), checked against the live replies.
- **Chunks** (one message part each): `[0]` text, `[1]` `[drive file id]` for an uploaded file,
  `[8]` role (`user` or `model`), `[12]` `[mime, base64]` for inline data, `[18]` token count,
  `[19]` = 1 for a thinking summary, `[29]` the text again split into parts (each `[, text, ...,
  [12] = 1]` for thinking), `[32]` `[seconds, nanos]`. A model turn is several chunks: thinking
  text, generated images, then the answer. `aistudio` merges consecutive chunks of one role.
- **Run settings notes.** In all seven prompts `[3]` was empty; AI Studio's default
  temperature is then used. Its position (before top-p) is inferred from the order of the
  fields, not from a non-default value. Safety categories 7-11 and thresholds 1-5 are named
  with the public API's enums (all four categories with threshold 5 showed on one chat: "off");
  that naming is inferred. A Veo prompt keeps `[21]` the aspect ratio (`"9:16"`) and `[23]`
  `["<seconds>"]`.
- **Not seen:** a system instruction with text (none of the six chats had one, so `[12][0]` as
  the text is from the page's class, not from a live value); a creation time (only the
  modified time, so `prompt get` shows no "created"); attachment names (Drive files carry only
  an id, and their mime type is not in the reply); audio/video/PDF inline attachments.
- **Pending inputs** (`[13][1]`) held one empty user chunk in every chat: the unsent draft box.

## A ShardX browser on a remote server (2026-11-23; free runs, one 1-second TTS)

- The ShardX profile runs on a Linux server (reached over SSH by `muse-browser-shardx`) and
  reports `navigator.platform` "Linux x86_64". AI Studio's speech page then runs on Ctrl+Enter
  only: Cmd+Enter sent from a Mac did nothing, and no `MakerSuiteService/` request followed.
  `PlaywrightUi` now picks the modifier from the page's platform.
- Over that slower link, reading an element's text after checking it is visible (two round
  trips) can wait out the timeout while Flow re-renders the node; `text_of` reads in one step.
- **Flow's agent settings moved (2026-11-23, free probes; same account's project).** The prompt
  box's gear is now a button named "Agent settings", and the only exact "Settings" left is the
  top bar's (view settings), so the old path (last "Settings", then "Image generation default
  model") waited 30 s and failed with "the page did not show what aistudio expected in time".
  The new layout, read with free probes only:
  - The gear opens a list in the agent panel: a "Back" button, the heading "Agent settings", the
    **Confirm before generating** radiogroup (radios "Always Agent will ask for confirmation
    before generating media." and "Never Agent will generate media and spend credits
    automatically."; the old `ASKS_FIRST` pattern still matches the first), a "Defaults" block
    with two buttons, **"Image defaults 🍌 Nano Banana 2.1, 16:9, 2 outputs"** and **"Video
    defaults Omni 1.2 Flash, 16:9, 1 output"** (inner text starts with an icon word, ends with
    `arrow_forward`), and "Memory" with "Add new". One read of a row gives model, aspect and
    count, so reading the defaults needs no further click.
  - A row opens that kind's page ("Back" returns to the list, a second "Back" to the chat; a
    reload also closes it). The page has radiogroup **"Model"** (radios named by the model:
    "🍌 Nano Banana Pro", "🍌 Nano Banana 2 Lite", "🍌 Nano Banana 2.1" for images; "Omni 1.2
    Flash", "Omni 1.1 Flash Leaving Dec 5", "Veo 3.1 - Lite", "Veo 3.1 - Fast Leaving Dec 5",
    "Veo 3.1 - Quality Leaving Dec 5" for video), **Aspect ratio** radios ("16:9", "4:3", "1:1",
    "3:4", "9:16" for images; "16:9", "9:16" for video), **Number of outputs** radios ("x1" to
    "x4"), and, for images only, **Thinking level** radios ("Low", "Medium", "High": here "High",
    "Extra thorough"). Only one kind's radios are on the page at a time, so every group is the
    first match (the old panel showed both kinds and needed an index).
  - **No Save button.** Each choice is saved at once: one `batchexecute` `Kcr7Ub` call (status
    200) per radio changed, and the value survives a reload. A model change also sent `WuwhI`
    once. aistudio now waits for `Kcr7Ub` after each change instead of pressing Save.
  - **Keys.** The aspect and count radios (Material button toggles) take Enter. The model radios
    are visually hidden native inputs and **ignore Enter**; a click event on the input
    (Playwright `dispatch_event("click")`) selects one. The probe changed image count x2 to
    x3 and back, and the image model to Nano Banana Pro and back to 2.1, then confirmed the
    defaults read "Nano Banana 2.1, 16:9, 2 outputs" after a reload.
  - A model whose name is a prefix of another ("Nano Banana 2" and "Nano Banana 2 Lite" and
    "Nano Banana 2.1") needs an anchored match; a note such as "Leaving Dec 5" follows the
    label in a radio's name but not in the row's summary.
  - **Not handled:** "Nano Banana 2 Lite" (new, price not measured; `flow image` still knows
    only Nano Banana 2.1 and Pro) and the image Thinking level (aistudio leaves it as it is).
  - `FlowPage.read_defaults`/`apply_defaults` use this layout when a button named "Agent
    settings" is there (waited for up to 3 s) and otherwise the older tune panel. Not checked
    whether aistudio's own Chrome profile gets the same layout.
- **No "Start new session" (2026-11-23).** The chat header now holds "Open session history"
  (icon `forum`), "Agent settings" and "Close", under the heading "Untitled session" (or the
  session's title) and, in an empty session, the greeting "Hi ..." with suggestion cards. A
  button named "Start new session" is not on the page, so `FlowPage.new_session` failed with
  "button 'Start new session' not found". "Open session history" opens a list with "Back" and
  **"Create new session"** (icon `edit_square`); `new_session` goes through it when the old
  button is missing.
- **A finished image has no status in the project list (2026-11-23).** In `Zzl0ze`, the image
  made by the free run came as one row with `[5][8]` empty (the old status slot, so `status`
  None) and `[5][13]` = 822427 (its size); the prompt sits at `[5][6][2][0][0]` and `[5][1]` is
  empty, and the links are `lh3.googleusercontent.com/asb/...` (not the `flow-content` host the
  parser looks for). The chat reply is never read on this profile (WebChannel), so the run waits
  its 240 s, then looks the image up in the project; `_made_in_project` required status 3 and
  reported "agent had not finished replying" although the image had existed for minutes (found
  by listing the project afterwards: `flow media`). A row with no status and a size now counts
  as finished.
- **A free image on this profile, end to end (2026-11-23).** `flow image "a red fox in snow" -m
  nano-banana-2.1 --count 1 -o fox-flow.png` wrote the image and spent 0 credits (25050 left):
  the run set the project's image count from 2 to 1 (one `Kcr7Ub`), sent the message, waited
  the full 240 s because no chat reply is read, found the image in the project, downloaded it
  from `flow-content.google/image/...` and restored the count to 2 (one more `Kcr7Ub`). The
  file is JPEG data (the `.png` name draws the existing extension warning). Without `--count`
  the project's default of 2 outputs makes `-o FILE` an error ("2 outputs need -o to be an
  existing folder") before anything is sent.

## Flow Agent switch and the account menu (2026-12-04; free probes, one free `flow credits`)

- **The home page lost "Account details".** Its top bar now holds Flow Music, Flow TV, "Product
  help" and "More options" (About Flow, Learn Flow, feedback, legal, privacy, "Delete all
  projects": no credits). `flow credits` waited 30 s for the button and failed with "button
  'Account details' not found". A project page still has it: a `div[role=button]` named
  "Account details" whose panel reads "642 Google Flow credits Resets Dec 10 at 9:06 AM", so
  `credits` now opens the first project from the home page's `UpteDb` list when the home page
  shows no menu (and says so when the account has no project).
- **A project's prompt box can be the plain generator.** The box read "What do you want to
  create?" with "Add ingredients to the prompt box", "Settings trigger" (🍌 Nano Banana 2.1 x2),
  a **"Flow Agent"** switch (`aria-pressed="false"`, icon `spark_off`) and "Start generation";
  no "Agent settings" and no session buttons. `flow image` then fell back to the older tune
  path and failed with "the page did not show what aistudio expected in time" before any
  upload or generation.
- Switching "Flow Agent" on shows the agent inline: an onboarding note ("Your agent is
  active!"), "Hey <first name>, what do you want to create?", **"Use side panel"**, the box "Describe
  your goal", "Agent settings" and the switch (pressed). "Use side panel" moves it into the
  2026-11-23 side panel ("Untitled session", "Open session history", "Agent settings",
  "Close", suggestion chips, box "What do you want to create?"), and the switch disappears.
  The side panel survives a reload. "Close" on the panel returns to the inline box, and the
  switch can be turned off again (how the probe left the page).
- aistudio now switches the agent on and opens the side panel before reading settings or
  starting a session; with the side panel already open it does nothing new.
- **Image defaults lost the aspect radios (same day).** The "Image defaults" page now has
  radiogroup "Model", a menu button **"Aspect ratio: 16:9"** (`aria-haspopup="menu"`), the
  "x1"–"x4" toggles and Thinking level ("Low", "Medium", "High"). The menu's items are
  `menuitemradio`: "8:1 Wide banner", "4:1 Panoramic", "21:9 Cinematic", "16:9 Widescreen",
  "3:2 Photo", "4:3 TV", "5:4 Print", "1:8 Skyscraper", "1:4 Tall banner", "9:16 Stories",
  "2:3 Poster", "3:4 Portrait", "4:5 Social", "1:1 Profile". "Video defaults" still has the
  "16:9"/"9:16" radios. `flow image --aspect 1:1` waited for a "1:1" radio and failed, and
  so did restoring 16:9. aistudio now opens the menu and clicks the item; a free probe set
  1:1 x1 and restored 16:9 x2, each choice saved by one `Kcr7Ub` as before. aistudio still
  offers only the five older image ratios.

### Flow asks in chat text, with no card (2026-12-04, from a user's screenshot)

- With Flow Agent on, a free Nano Banana 2.1 run can stop at a plain chat message instead of
  generating: "I will generate 2 images using Nano Banana 2.1 in 3:4 aspect ratio, ... Generating
  2 images will cost 0 credits (Free). Do you want to proceed?". There is no permission card and no
  Approve radio; typing "yes" in the prompt box starts the generation.
- aistudio reads "Generating N image(s)/video(s) will cost C credits ... Do you want to proceed?"
  from the agent message. C = 0: it types yes when the plan sentence matches count, model and
  aspect. C > 0: it is a quote (`quote_source` "chat") under the normal `--max-credits` and plan
  checks, answered by typing yes or no. Not yet seen live with a price; the paid form is assumed
  to use the same sentence.

### "Confirm before generating" radio renamed (2026-12-08, free read)

- In Agent settings ("Settings for the agent within this project") the radios are now named
  "Always info" and "Never info" (an info icon). aistudio matched only "Always ... ask for
  confirmation", read Always as Never, and refused every image with "Flow's agent is set to
  generate without asking first". It now matches both names, never the chat cards' "Always
  approve in project". The setting is per project.

## Nano Banana 3 (live 2026-12-12)

- **Image defaults models and tuning controls.** On the "Image defaults" page, the Model
  radiogroup lists **Nano Banana 2 Lite**, **Nano Banana 2.1** and **Nano Banana 3** (**Nano
  Banana Pro** is gone; `flow character create` still has its own separate "Select model family"
  picker).
  - **Nano Banana 2 Lite does not stick as an image default:** choosing it on the Image defaults
    page saves **Nano Banana 2.1** instead (the row then reads "Nano Banana 2.1"), so `flow image`
    refuses `-m nano-banana-2-lite` (`flow character create` keeps it).
  - **Resolution** radios (`1k`, `2k`) appear only when **Nano Banana 3** is selected.
  - **Thinking level** radios (`Low`, `Medium`, `High`) appear for **Nano Banana 2.1** and
    **Nano Banana 3**; **Nano Banana 2 Lite** has none.
  - **Aspect ratio** menu button (`Aspect ratio: 16:9`) opens 14 `menuitemradio` items:
    "8:1 Wide banner", "4:1 Panoramic", "21:9 Cinematic", "16:9 Widescreen", "3:2 Photo",
    "4:3 TV", "5:4 Print", "1:8 Skyscraper", "1:4 Tall banner", "9:16 Stories", "2:3 Poster",
    "3:4 Portrait", "4:5 Social", "1:1 Profile".
- **Prices (0 credits across all three image models).** The image edit box quotes **0 credits**
  for Nano Banana 2 Lite, Nano Banana 2.1 and Nano Banana 3 alike. With "Confirm before
  generating" set to Always, the agent quotes the price in chat before generating, so the earlier
  CLI gate that refused image models other than Nano Banana 2.1 is no longer needed.
- **Image page "Download media" menu and upscale (`SPrCad`).** On `/project/<pid>/edit/<media_id>`,
  the **"Download media"** button opens `button[role=menuitem]` entries that depend on the image's
  native size:
  - **1K image** (Nano Banana 2.1, or Nano Banana 3 at `1k`): **"1K Original size (1K)"**,
    **"2K Upscaled"** and **"4K Upscaled"** (for Nano Banana 3 images, 4K shows caption
    **"Upgrade"** and is a disabled `button[role=menuitem][disabled]` on this account's plan;
    also disabled with "Upgrade" for an older Nano Banana 2.1 image, measured 2026-12-12).
  - **2K image** (Nano Banana 3 default): **"2K Original size (2K)"**, **"4K Upscaled"**
    (disabled, "Upgrade") and **"8K Upscaled"** (disabled, "Upgrade").
  - **No browser download event.** Clicking **"2K Upscaled"** sends one `batchexecute` RPC
    `rpcids=SPrCad` (`FLOW_RPC` marker). The decoded inner payload is a 2-element list
    `[<record list: media id, prompt, ...>, "<base64 PNG>"]` — the last element is the
    base64-encoded upscaled PNG (9.4 MB string for 2986x1280) — followed ~4 s later by a toast
    "Upscaling complete, your image has been downloaded!".
  - **Cost:** **2K upscale = 0 credits** (1050 before, 1050 after two upscales), so `--upscale 2k`
    needs no `--max-credits`. 4K and 8K remain unmeasured and still require `--max-credits > 0`.
- **Live measurements (2026-12-12):**

  | capability | result | credits |
  |---|---|---|
  | NB3 image, defaults (2k, Medium), 16:9 | 2720x1530 PNG | 0 |
  | NB3 1k, High thinking, 21:9, x2 | 1493x640 each | 0 |
  | NB3 1:1 "transparent background" prompt | RGBA 2048x2048, 60% transparent pixels | 0 |
  | NB 2.1, Low thinking, 1:8 | 352x2928 | 0 |
  | Upscale 1K -> 2K (Download media > 2K Upscaled) | 2986x1280 from 1493x640, via SPrCad reply | 0 |
  | Upscale to 4K/8K of an NB3 image | menu says Upgrade (disabled on this account's plan) | - |
  | NB 2 Lite as image default | Flow saves 2.1 instead | - |
  | Upscale to 4K of an NB 2.1 1K image | menu says Upgrade too | - |
  | Image editor: segment "Birch trees" > Remove > "Apply 1 change" (NB3) | new media, trees gone | 0 |
  | Sticker Maker: Write a Prompt, Die-cut vinyl, Generate | RGBA 1024x1024, 63% transparent, saved to Flow | 0 |
  | SVG Editor: Create from prompt, Save to gallery | 4 images: sun and bicycle layers (RGBA), background plate, full composite; the text "RIDE" stays a live text layer | 0 |
  | Image Extract: sample, Export layer PNG | the "Running Dog" cut-out layer (RGBA) | 0 |
- **Named object segments in the image editor (live 2026-12-13).** Opening
  `/project/<project_id>/edit/<media_id>` detects named objects within ~5-30 s as
  `button.segment-box` elements whose `aria-label` is the object's name ("Cat", "Bicycle",
  "Potted plant", "White wall"; names can repeat, e.g. "Wooden door" twice). A synthetic JS
  click on a segment is unreliable; focusing the button and pressing Enter (or a real mouse
  click at its centre) selects it and opens a toolbar with **Edit**, **Extract**, **Color** and
  **Remove** plus a "Describe changes for the \<name\>" box. Toolbar locators time out on a
  second segment after re-render, so real mouse clicks at the last visible matching button's
  centre are used.
  - **Remove** adds a `"Remove the <name>"` chip to "What do you want to change?".
  - **Edit** types into "Describe changes for the \<name\>" and presses Enter, adding a
    `"<Name>: <instruction>"` chip.
  - **Color** opens a `"Hex color"` textbox (e.g. `#10B981`); filling `#RRGGBB` and pressing
    Enter adds a `"<Name>: #RRGGBB"` chip. There is no Done button for Color; the top-right
    "Done" (`aria-label="Done editing"`, y≈38 px) closes the editor.
  - **Extract** opens a panel with two options, **"Remove background NB3"** and **"Extract
    NB3"** (accessible names include the icon ligature, e.g. `library_add Extract NB3`), and a
    panel **"Done"** button below the top bar (centre y > 120 px). Neither option is chosen when
    the panel opens: Done alone only closes it. Press an option (real pointer click), then Done:
    the work starts at once (`"Extracting..."` toast, no Apply step). Extract makes an RGBA PNG
    of only that object (2720x1530, 90% transparent, ~1 min, 0 credits) as a new media in its
    own workflow; Remove background (the object kept, the rest transparent) joins the source
    image's workflow.
  - Adding a chip hides the segment boxes; pressing the left-rail **"Select"** button brings
    them back so multiple chips can share one **"Apply N change(s)"** (`done_all`; real pointer
    click required; ~3 min, 0 credits). The editor URL does not reliably change after Apply, so
    the new media is detected by polling the project's media list. Next to Apply, **"Settings
    trigger"** (showing the model, "Nano Banana 3" by default; 2 Lite, 2.1 and 3 offered) opens
    a panel with "Original" aspect, model, "1k" / "2k", "Thinking level" Low/Medium/High, and
    `"Generating will use 0 credits"` (`"0 credits"` is a link).
  - **Versions share a workflow.** Every applied change (and Remove background) adds a new media
    to the source image's workflow (`workflow_id`, field [2] of the project's media record). A
    tile in the project grid opens `/edit/<workflow_id>` on the newest version; the right-hand
    history column lists the versions oldest first (img alt "Tile displaying a user's image";
    the shown one is the thumbnail button with `aria-current="true"`), and pressing a tile shows
    that version. After a workflow gained versions, `/edit/<media_id>` of a version showed a
    blank editor (no image, no segments), so `flow image-edit` opens the workflow and presses
    the version's tile (scrolled into view first: the oldest can sit above the top edge).
  - Measured with `flow image-edit` (0 credits each): Edit "make it a vintage green bicycle" +
    Color "#2255FF" on the pot, one Apply: 84 s; Remove "Bicycle" on an older version: 67 s;
    Extract "Potted plant": 61 s; Remove background "Bicycle": 62 s.
- **New Google template Flow Tools (8 added).** `flow tool list --kind template` now includes 8
  new Google templates: **SVG Editor**, **Image Extract**, **Parallax Poster**, **Blueprint
  Editor**, **Image Brush**, **Collage**, **Sticker Maker** and **Form Fill**. Their code calls
  new Flow APIs `Flow.generate.imageLayers` and `Flow.generate.svgLayers`, so `flow tool use`
  needs `--allow-spend`; every open of a template adds a "Remix of <name>" to the user's tools.
  Sticker Maker opens behind a quickstart dialog ("Import Images" / "Write a Prompt"): press one
  of them first. Slow AI steps (Image Extract's "Apply prompt edit", "Upscale and enhance") keep
  running after the step returns; wait with `@LABEL` or `?TEXT` before exporting.
- **Form Fill and Parallax Poster through `flow tool use` (live 2026-12-13, sochahe22111131).**
  Form Fill: "Text Input=AISTUDIO", "Liquid Chrome", "16:9", "Generate", wait "?Render complete":
  105 s, 0 credits; the render (`Flow.generate.image` with Nano Banana 3) is a 1344x756 PNG in
  the project, plus the uploaded silhouette (960x541 JPEG). The default form is a circle, so
  the text is moulded into it. Parallax Poster: "Generate ✦", "Describe it=<brief>", "2:3",
  "Generate" (~2.5 min, then "Try again" / "Use poster"), "Use poster" splits it with
  `Flow.generate.imageLayers` into a background and 4 layers (186 s in all, 0 credits; 6 images
  saved to the project). The tool keeps its project (autosave) and reopens on it, without the
  start screen. Export > Video > Render failed in the ShardX browser: "THREE.WebGLRenderer:
  Error creating WebGL context" (no WebGL on the VPS). Image Brush, Collage and Blueprint Editor
  are mouse-driven editors (paint strokes, drag pieces, draw rooms); not wrapped.
- **What `flow layers`, `flow sticker` and `flow svg` rely on (from the same live session).**
  Image Extract lists its layers as `.fl-layer-row` rows (`data-id`, `data-idx`) whose thumbnail
  `img` holds the full layer as a base64 PNG or JPEG data URL, named by its `alt`; while it
  splits, an `img.fl-slicing-img` shows and the screen says "splitting" / "being layered".
  SVG Editor draws the scene as one large inline `<svg>` (base64 image plates over 20 MB were
  seen, and `<text>` stays live text); the UI's icon SVGs are under 2000 characters, so the
  largest changed `<svg>` is the scene. "Save to gallery" adds one image per layer plus the
  plate and the composite to the project. Sticker Maker's "Export" saves one RGBA PNG to the
  project. Opening a template the user has no remix of redirects to a new `/tool/<id>` for
  "Remix of <name>"; the commands reuse a single existing remix and need `--allow-remix`
  otherwise; opening the template again redirects to that same remix (no second copy).
  Image Extract splits a picture as soon as it is set on its first "Layers" file input (it is
  uploaded with `Flow.upload(..., isHidden: true)`, no rights question shown) and replaces the
  previous scene; the split took ~40 s and scales the long edge to at most 1200 px (`maxEdge =
  1200` in its code; a 352x2928 source gave 182x1449 layers). SVG Editor's gallery save uses
  `Flow.media.saveLayeredSvg()` when Flow has it and falls back to flat PNGs via `Flow.save()`;
  it has no `.svg` download, so the CLI serialises the canvas `<svg>` itself (live 2026-12-13:
  a 22 MB `scene.svg`, 4 image plates + the title as live `<text>`, renders on its own in
  Chrome; that save added one image to the project). An editor that kept its last scene shows
  the prompt box without the "Create from prompt" start screen. Image Extract keeps its hidden
  `img.fl-slicing-img` in the DOM after a split, so only a shown one means it is busy. Sticker
  Maker loads `mediabunny` from cdn.jsdelivr.net: where that host does not resolve (seen for a
  few minutes from a Vietnamese ISP, whose resolvers answer `jsdelivr.net` with 1.2.3.4), Flow
  shows "Failed to load external package" and the tool never starts; it worked again once DNS
  did. `flow sticker --style die-cut` then gave an RGBA 1024x1024 PNG with the Gemini sparkle
  mark in a corner and no visible white die-cut border (0 credits). Credits stayed the
  same across all three (0 credits).
- **SVG Editor restores every saved scene, and that can run a small browser out of memory
  (live 2026-12-13).** On opening, the editor shows "Restoring editable layers..." for 20-160 s
  and puts its earlier scenes back into the page, as separate `<svg>` elements of 20-50 MB
  each (22 `<svg>` after four runs, three of them 32-48 MB). Reading their `outerHTML` while
  it restores took 26-93 s per call, so the CLI compares element counts, `<image>` href
  lengths and `<text>` instead, and serialises only the new scene once. Typing before the
  restore ends made the old scene look like the new one (a "NIGHT" prompt returned the
  earlier "RIDE" scene), so the CLI waits for the restore to finish first. On a ShardX VPS
  whose launcher service has `MemoryMax=6G` shared by every profile, the editor tab
  (about 1 GB anonymous plus 0.5 GB shared memory) was killed by the kernel's cgroup
  out-of-memory killer during the restore three times in a row; the CLI then reports "could
  not read the tool's screen". Each run adds one more saved scene, so it gets worse with use.
  Sticker Maker and Image Extract were not affected.
- **SVG Editor scenes are stored per Flow project (live 2026-12-13).** The editor keeps its
  canvas in `Flow.storage` under fixed keys (`svgEditor.layers.v1`, `svgEditor.settings.v1`),
  and every new prompt adds its result as more layers to that canvas. That storage is
  per project: in the project used for testing, raising the ShardX cap to 8 GB stopped the
  kernel kills, but the tab still died about 100 s into the restore. In a newly created,
  empty project the same command finished in 231 s: a 19.6 MB `scene.svg` with "MOON" as
  live text, 1 gallery image, 0 credits. So the fix is a new project, not more memory.
- **Gemini app (`gemini.google.com`, live 2026-12-15, Pro account, ShardX browser).**
  - **Chat is page-driven.** Sending a prompt streams over a WebChannel to
    `geminiweb-pa.clients6.google.com/v1/processSession` carrying an `Authorization` header, so
    `aistudio gemini chat` drives the signed-in page (`https://gemini.google.com/app`, where
    `/agent` redirects to `/app`, or `/app/<hex>` to continue conversation `c_<hex>`). Sign-in is
    checked via `a[aria-label^="Google Account:"]` (redirects to `accounts.google.com` raise
    `AuthError` in `ui.goto`). Typing into `div[contenteditable="true"]` ("Enter a prompt for
    Gemini") and pressing Enter sends the message; the URL moves to `/app/<hex>`, a new
    `model-response` (`message-content div.markdown`) streams in, and once finished its
    `message-actions` renders a `"Copy"` button. The CLI waits for `model-response` count to
    increase, `"Copy"` to appear, and the text to stay unchanged across two ~1 s polls, then reads
    the exact markdown via `hNvQHb` (falling back to the DOM text with a warning).
  - **In-page `batchexecute` reads.** `POST /_/BardChatUi/data/batchexecute` requires
    `X-Same-Domain: 1` and form encoding. In `page.evaluate`, `window.WIZ_global_data` was
    `undefined` on `gemini.google.com`, while `document.documentElement.innerHTML` holds the WIZ
    tokens (`"<key>":"([^"]*)"`): `SNlM0e` (`at`), `cfb2h` (`bl`) and `FdrFJe` (`f.sid`), sent
    with query `rpcids`, `source-path`, `bl`, `f.sid`, `hl=en`, `_reqid` (5 digits), `rt=c` and
    body `f.req=[[[rpcid, args_json, null, "generic"]]]` + `at`:
    - `otAQ7b` (`[]`): `inner[15]` lists selectable models (`[0]` id, `[1]` name, `[2]`
      description, `[11]` label, `[19]` the name the picker shows). `[1]` and `[12]` are not
      reliable names: Auto has `[12]="Adapts to your needs"`, and 4 Neon has `[1]="Neon"`. The Pro
      account listed **Auto**, **4 Hydrogen** and **4 Neon**; **4 Carbon** is omitted from
      `otAQ7b` because it is an Ultra upsell.
    - `MaZiqc` (`[50, null, [0, null, 1]]`; the web UI asks for 13): `inner[2]` lists
      conversations newest first as `["c_<hex>", title, null, null, null, [seconds, nanos], ...]`.
    - `hNvQHb` (`["c_<hex>", 10, null, 1, [0], [4], null, 1]`): `inner[0]` lists turns **newest
      first**, with `t[0]=["c_<hex>", "r_<hex>"]`, `t[2][0][0]` prompt text,
      `t[3][0][0][0]="rc_<hex>"`, `t[3][0][0][1][0]` markdown answer, `t[3]` carrying both the
      shown name (`"4 Hydrogen"`) and model slug (`"gemini-4-hydrogen"`), and
      `t[4]=[seconds, nanos]` created.
  - **Model picker and first-run notice.** `[data-test-id="bard-mode-menu-button"]`
    (`aria-label="Open mode picker, currently 4 Hydrogen"`) opens the menu named by its
    `aria-controls`, holding `gem-menu-item[role="menuitemradio"]` items (`data-mode-id`,
    `aria-checked`; texts `"Auto Adapts to your needs"`, `"Everyday help 4 Hydrogen"`,
    `"Deeper analysis 4 Neon"`, `"Code & complex work 4 Carbon"`) plus `role="menuitem"`
    `"Thinking level"`. On the Pro account, 4 Carbon had
    `data-mode-id="upsell_MODE_CATEGORY_ULTRA"` (refused with `ValidationError` before sending).
    Accounts that never accepted Gemini's first-run dialog show `.interstitial-tos-container`
    ("Let's get started … Chats help train generative AI … Get started"), which intercepts real
    mouse clicks; typing + Enter and DOM `element.click()` via `page.evaluate` work with it open,
    so the CLI never presses `"Get started"` and emits a warning instead.
  - **What the live runs showed.** A message took 23-43 s end to end (minimized ShardX browser,
    4 Neon). The model picked with `--model` stays picked for later chats in that profile. The
    picker button can show a shorter name than the option ("Neon" for "4 Neon"). Right after
    the answer shows, `hNvQHb` can still end at the previous turn (a follow-up first read back
    the earlier answer), so the CLI re-reads until the newest turn's prompt is the one it sent.
    Answers that used code execution carry the code and its output as fenced blocks tagged
    `python?code_reference&code_event_index=N` and `text?code_stdout&code_event_index=N` before
    the reply; the CLI drops those blocks. Model slugs in `hNvQHb`: `gemini-4-hydrogen`,
    `gemini-4-neon`, and `gemini-4-gluon` for a short prompt sent on Auto (a model the picker
    does not list). A second Pro account listed the same three models; its picker
    showed no 4 Carbon option at all (no upsell entry), and its picker button rendered a few
    seconds after the prompt box, so the CLI waits up to 15 s for it.

## What Google changed in December 2026 (live 2026-12-22; free probes and quotes only)

- **Pages that never reach "load".** Over the ShardX proxy, Flow answered in 1.1 s and was usable
  at 4.7 s, but `load` had not fired after 30 s (videos and images still loading), so every
  `flow` command failed in `Page.goto`. The CLI now opens a page to `DOMContentLoaded` and gives
  `load` a few seconds more, and waits up to 60 s for a Flow page's own box.
- **Flow video models.** Agent settings, "Video defaults" lists only **Omni 1.2 Flash** and
  **Veo 3.1 - Lite**: Omni 1.1 Flash, Veo 3.1 Fast and Veo 3.1 Quality ("Leaving Dec 5") are gone.
  The clip editor's box now names Omni 1.2 Flash. One edit of an 8 s Veo 3.1 Lite clip cost
  **24 credits** (no quote). A clip that the project no longer lists (its scene was probably
  in Trash) opens an editor page with no clip and no box.
- **Omni 1.2 Flash lengths.** Flow's help gives 3 to 10 s for everyone and up to 15 s on a Google
  AI plan: 3 credits a second at 720p to 10 s, then 6; 360p is 1, then 2. A 15 s quote on a Pro
  account read **60 credits** (10 x 3 + 5 x 6), declined. 8 s "at 360p
  resolution" was quoted **8 credits** and the plan named 360p, so the message alone sets it.
- **Lyria 4 in AI Studio** (`lyria-4`, $0.10 a request, 45 s to 5 min). Its page has a new layout:
  the prompt is an open textbox "Describe the music you want to generate" and the button reads
  "Generate Ctrl"; there is also "Add audio to the prompt" (not driven by the CLI). Lyria 3 Clip
  and 3.5 keep the old layout (a "Describe the music…" button first). On an account without a
  plan, Lyria pages show the heading "Unlock Lyria …" and no way to generate.
  **Generate sends `CreateInteractionStream`, not `GenerateContent`** (read with every POST after
  the click blocked): `[1, null, null, [null x17, [3], null, null, null, ["models/lyria-4"],
  null x8, [[[[[[["<prompt>"]]]]]]]], "!<token>", …]`. The first real run
  waited 300 s for `GenerateContent` and saved nothing. The second was captured: "…, 60 seconds"
  gave a 58.2 s MP3 (48 kHz stereo, 1.4 MB), the reply complete about 80 s after the click.
  **Reply:** `resp[0]` is a list of events. An event's `[18]`/`[19]` is the job (`["", 1 | 3, …]`,
  3 at the end); `[9]` opens and `[11]` closes a part; `[10]` is `[index, part]`: `[[text]]` (a
  song plan in Markdown), `[null x6, ["<signature>"]]`, or `[null, null, [7, "<base64 MP3>"]]`.
  The song is not in the saved prompts. How a refusal or a longer song (more audio events?) looks
  is not known; the CLI joins every audio event.
- **Gemini Transcribe 1** (`gemini-transcribe-1`) opens the same page and switches as
  `gemini-3.5-transcribe`, but with "Speaker labels" off. Both have a "Primary language" choice.
- **Gemini app.** On a Pro account the picker is Auto, **Helium** and **Neon**: Helium took over
  Hydrogen's id (`56fdd199312815e2`) and the names lost their "4 ". An account whose plan ended
  lists only Auto. A chat with `--model helium` answered; its slug is `gemini-helium`.
- **Flow Music has Lyria 4, not supported by the CLI yet.** Read from the site's public scripts
  (no ShardX profile is signed in to flowmusic.app, so nothing was captured): `selected_model`
  "Lyria 4" uses two tool calls in place of `audio__create_song`. `lyria__write_song_plan`
  `{user_intent, reference_clip_ids, lyrics?, region_edits, title?}` returns `song_plan_id`; then
  `lyria__generate_song` `{song_plan_id, prompt_strength, seed?}`. BPM, length ("length m:ss") and
  "instrumental, no vocals" are words in `user_intent`. Covers, extensions and section
  replacement use `reference_clip_ids` and `region_edits` (`start_s`, `end_s`). Its credit price
  is unknown.
- **Colab CLI 1.0** will need a new `colab auth` and a Google Cloud quota project (issue #289), so
  the dependency is held below 1.0.
- **Paid runs, 2026-12-22 (with the user's OK).** `flow video` Omni 1.2 Flash, 3 s at 360p: 3
  credits, a 360x640 file of 3.0 s with sound, model key `macaron_cookie_t2v_3s_360p`. Veo 3.1
  Lite, 8 s: 10 credits. `flow edit`: 24 credits, model key `macaron_cookie_edit` (it was
  `abra_edit`), done about 55 s after Start.
- **The CLI missed its own finished clips.** Both `flow video` runs above were done in Flow about
  3 minutes in, but the CLI still waited when it was stopped at 590 s; why the page's polls did not
  carry them was not captured. The edit was missed because of its new model key. The CLI now asks
  Flow itself every 20 s (`Zzl0ze` for a new clip when Start did not name it, then `as29s` for
  each clip still without a link) and
  accepts any model key ending in `_edit`.

## NotebookLM / Gemini Notebook (live 2026-12-28)

`aistudio notebooklm` calls notebook.google.com directly with a profile's saved cookies; no browser.
Request formats that change or make something were first taken from notebooklm-py 0.8.7 (MIT, Teng
Lin), used as a reference only, then checked live as listed below.

**Framing.** `GET /` holds the page token `SNlM0e` (sent as `at`), `FdrFJe` (`f.sid`) and `cfb2h`
(`bl`). Calls are `POST /_/LabsTailwindUi/data/batchexecute?rpcids=ID` with
`f.req=[[["ID","<params JSON>",null,"generic"]]]`. A refusal is a `wrb.fr` frame without a payload and
a status in slot 5 (`[5]` not found, `[3]` bad request, `[8]` limit). A question goes to
`…LabsTailwindOrchestrationService/GenerateFreeFormStreamed`; the reply streams growing versions of
the answer. Only a chunk whose block says kind 1 is the answer (2 is the model's progress), and slot
4 `true` marks the last one. Strings can hold U+2028, so split replies at `\n` only.

**Checked live** (free, on a test notebook): list, get, create, rename, emoji, copy, delete; add
text, Markdown, PDF, a web page and a YouTube video; rename, append, text, HTML, guide, search,
freshness, copy, delete, clean; notes; labels; collections; chat settings; viewer level; sharing
state; summary, suggestions; settings, quota, format choices.

- A copied notebook reports 0 sources for a few seconds; they are there soon after.
- `REFRESH_SOURCE` on a web page is refused with status 3. Only Drive sources can be read again.
- The source list is newest first.
- CREATE_NOTE ignores the text it is given, so a note is created empty and then updated.
- A note's time is its last change.
- Mind maps made some time ago are notes whose text is JSON (`name`, `children`); newer ones are
  products of kind 4, variant 4.

**Quota.** `EylDcb` (`[null]`) gives the used percent of a 5-hour (1) and a weekly (2) window and an
estimate per action code: 1 audio 8.7, 2 video 9.4, 3 cinematic video 63.8, 4 short video 7.5, 5
infographic 0.9, 6 slides 6.9, 7 report 1.7, 8 table 1.3, 9 flashcards 0.6, 10 quiz 0.7, 11 mind map
0.13, 13 slide edit 0.5, 15 deep research 2.3, 17 fast research 0.09, 18 question 0.025. Codes 25 to
36 (0.02 to 15.1) have no known name.

**Actions without a name.** The page shows an "Estimated use" bar for the options chosen in a
"Customize" dialog. Matching those bars with the listed estimates names some codes: 25 site 1.9, 26
comic one-page 2.0, 27 comic medium 4.9, 28 comic long 9.9, 30 immersive audio 15.1 (the bar is the same
for 5 and 40 minutes). The others stay unknown, and aistudio shows them without a name.

**Making a product.** The page's CREATE options are now
`[2,null,null,[1,…,[1]],[[1,25,4,8,10,14,2,3,6]]]`. These requests were read from the page with the
create call blocked, so nothing was made:

- Comic (type 12): row slot 38 = `[[prompt, language, style, null, null, null, format, length]]`; style
  6 default, 1 watercolor, 2 kawaii, 3 fantasy; format 0 landscape, 1 portrait; length 1 one page, 2
  medium, 3 long.
- Site (type 10, a file): row slot 24 = `[null×5, [1, prompt, language]]`.
- Immersive audio (type 1): settings slot 0 = prompt, slot 6 = format 6, slot 8 = minutes (5, 10, 20,
  30, 40).
- Slides: length 3 default, 2 short.
- "Generate later" adds `null, null, null, [1]` after the product.
- A cinematic video is sent without a language or a look. A mind map takes a language (slot 3).

**Data tables are gone.** The Studio panel has no "Data Table" tile, and every CREATE of type 9 was
refused with status 3. Old tables can still be read, copied, downloaded and exported to Sheets.

**Made live** (2026-12-28, on a test notebook): questions with follow-ups, fast and deep research with
import, mind map, flashcards, quiz, custom report, infographic, audio, short video, slides and one
slide edit; the products were downloaded. A report was exported to Docs and an old table to Sheets.
The public link was turned on and off. All of it used 12.1% of the 5-hour window, against about 30%
estimated.

Later the same day: a one-page comic, a site, a 5-minute immersive audio (it came out 3:29 long),
an interactive report, a reviewed slide deck, a comic page revision and a quiz with `--later`.
Together they used 22.3%. Exact charges: slides 6.925 (on approval; the draft itself did not
show in the count), comic revision 0.6 (so action 29 is the comic revision).

**Not made live:** cinematic video, an immersive audio with `--show`/`--voice`/`--soundscape`, and a
deck with added or moved pages. Their requests match what the page sends.

- **Site file.** Row slot 24: slot 3 is the HTML file; slot 2 is Drive's viewer, whose reply is a small
  JSON, so a download from it "works" but is not the page.
- **Interactive report** (type 11, the page's default report): CREATE slot 34 = `[null, [prompt, language,
  null, template]]`, template 1 Learning Overview, 2 Executive Overview. In the list, 34→0→0→0 holds
  the blocks: slot 2 = `[spans, [null, level], null, bullet]`, a span is `[from, to, [text, marks]]` with
  marks 0 bold, 1 italic, 9 formula; level 5 is a section, 6 a sub-section; a bullet is `[null, null,
  depth, {"101": "•" or "1."}]`. A block with only slot 12 = `[id, 1]` stands for a product the report
  offers; `v9rmvd` with that id gives its row (status 5, suggested).
- **Review first.** `[1]` at index 5 of CREATE. The product waits with status 6 and its plan at row slot
  30 = `[[[text], …]]`. `hRBcub` `[options, id]` goes on; `[options, id, null, [[feedback]]]` changes the
  plan and goes on at once, without a second draft.
- **Page changes** (`KmcKPe`): `[options, id, [[[index, text], …], [[text], …], [order]]]`: changed pages,
  new pages, then the new order when it changes (0-based, a new page is -1, a deleted page is left
  out). It works for decks (type 8) and comics (type 12). Pages are at slot 16→2 or 38→2 as
  `[[url, width, height], what it shows, its words]`.
- **Immersive audio** settings: slot 7 show type (`investigative`, `field_tape`, `explainer`, …), slot 10
  voices `[[name, description], …]`, slot 11 soundscape. Ideas come from `otmP3b` `[options, notebook,
  sources, 12, null, topic, language]`; slot 3 of an idea = `[type, [null, voice, soundscape]]`.
- **Suggestion kinds** (slot 3 of `otmP3b`), as each dialog sends them: 1 audio, 2 brief audio, 7 video, 8
  quiz, 9 flashcards, 12 immersive audio. 13 is refused.
- **A session can be renewed while a long wait runs**: a list call then fails with status 16. Reading
  the page again, or the cookies a browser saved since, fixes it.

- A flashcard side can be `{"flashcardContentBlock": [{"type": "text", "content": …}]}`.
- In a citation, slot 5 holds `[[source id], passage id]`, and slot 4 is one list of text blocks.
