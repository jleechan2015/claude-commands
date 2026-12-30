---
name: decision
description: Generate a self-contained interactive HTML sheet for human-requested decisions with radio buttons, custom text boxes, drag-and-drop image attachments, inline images/video, evidence/Gist links, Dark/Light mode toggle, and 3-layer auto-save. Alias /d.
---

# Decision Sheet (`/decision`, alias `/d`)

Use whenever the user asks for visual review or has multiple decisions to answer.

## Required Structure
1. **Never overwrite an existing HTML decision file — always create a new one:** Use a unique versioned/timestamped filename under a leased scratch directory (`diskm scratch-dir <topic>`), e.g. `<topic>-YYYY-MM-DD-HHMM.html` or `<topic>-v2.html`. Never overwrite, mutate, or reload a file the user may currently have open or be typing in. Keep all referenced local images/videos beside the HTML using **relative paths** (never cross-directory `file://` paths, which browsers block).
2. **Dark / Light mode toggle at the top, Dark Mode default:** Persist the chosen theme under a shared `localStorage` key across decision sheets (e.g. `decision_theme_v1`) and avoid pure `#000000` (WCAG 2.2 AA/AAA + Material 3 anti-halation + GitHub Primer neutrals):
   - **Dark (default):** `--bg: #0d1117`, `--card: #161b22`, `--input: #010409`, `--line: #30363d`, `--ink: #f0f6fc`, `--muted: #a5b0bd`, `--accent: #e5be6e`
   - **Light:** `--bg: #f7f5f0`, `--card: #ffffff`, `--input: #faf9f6`, `--line: #d1d9e0`, `--ink: #1f2328`, `--muted: #4d5661`, `--accent: #8a5a10`
   - Use readable base typography (`16px / 1.55`) and distinct checked-option borders/fills.
3. **Header summary** listing already-locked decisions separately from open questions (don't re-ask settled items).
4. **Every open question card (`<section class="q" data-qid="..." data-title="...">`) includes:**
   - Clear title, short plain-English "where you see it" context, and **inline visuals** (`<img>` / `<video controls preload="metadata">`) when the decision involves UI, art, motion, or layouts.
   - **Links to full raw evidence / GitHub file / unlisted Gist URL** whenever deeper context or source proof exists.
   - **Radio buttons** (`input[type="radio"]`) with one recommended option clearly marked.
   - **Always a custom text box directly underneath EVERY individual screen/image** (and beneath radios on text-only cards), never making two screenshots share one box. When a card holds multiple screens, key each textarea uniquely (`data-custom="<qid-or-img-id>"`) so auto-save and Markdown export never overwrite earlier notes.
   - **Drag-and-drop, paste (`Cmd/Ctrl+V`), and `+ Attach image` support inside every comment box:** show removable inline thumbnails (click to zoom, `×` to delete), compress large images via `<canvas>` (max `1280px`) before storing in `localStorage` (surface a clear warning on `QuotaExceededError`), keep full image data URLs in `Auto-save to Disk File…` / `Download JSON`, keep only text + filenames in the URL hash, and list `[Attached images: ...]` in `Copy Answers as Markdown`.
5. **3-layer auto-save on every click, keystroke, and image attach/remove (debounced ~150 ms + `beforeunload`):**
   - **Layer 1 (`localStorage`):** saves immediately under a unique per-file key with a live timestamped status (`Auto-saved · HH:MM:SS`).
   - **Layer 2 (URL hash `#a=<base64-json>` via `history.replaceState`):** keeps text answers (and image filenames, not base64 blobs) attached to the URL when copied or bookmarked (skip if >30 KB).
   - **Layer 3 (Direct disk file via `window.showSaveFilePicker`):** `Auto-save to Disk File…` button lets the user pick a `.json` file once so every edit (including attached images) writes straight to disk for agents to read directly (graceful message if browser lacks the API).
   - Restores from `localStorage` first when it contains image attachments (falling back to URL hash for text).
6. **Fixed bottom action bar:** `Copy Answers as Markdown` (formats crisp `- **<Title>:** <pick> — *<custom>* [Attached images: ...]` bullets), `Auto-save to Disk File…`, `Download JSON`, `Reset`, and live save status.
7. **Delivery:** Open the new file in a new background cmux browser tab when in cmux (`cmux browser open "file://..." --workspace <ws> --window <win> --focus false`), verify `document.title`, default `data-theme="dark"`, theme toggle, every `<img>` (`complete && naturalWidth > 0`), one text box/drop zone per screen, and a synthetic `DragEvent("drop")` test via `eval`, then share the absolute `file://` path in chat. Never steal focus or reload the user's previous tab.

## Reading Answers Back
- Accept pasted Markdown from `Copy Answers as Markdown`, downloaded JSON, or the linked disk JSON file directly (inspect any attached `images[].dataUrl` entries when present).
- Record each confirmed decision in its owning brief/bead before steering lanes.
