---
name: decision
description: Generate a self-contained interactive HTML sheet for human-requested decisions with radio buttons, custom text boxes, inline images/video, evidence/Gist links, and 3-layer auto-save. Alias /d.
---

# Decision Sheet (`/decision`, alias `/d`)

Use whenever the user asks for visual review or has multiple decisions to answer.

## Required Structure
1. **Self-contained local HTML** under a leased scratch directory (`diskm scratch-dir <topic>`), with all referenced local images/videos copied beside it using **relative paths** (never cross-directory `file://` paths, which browsers block).
2. **Header summary** listing already-locked decisions separately from open questions (don't re-ask settled items).
3. **Every open question card (`<section class="q" data-qid="..." data-title="...">`) includes:**
   - Clear title, short plain-English "where you see it" context, and **inline visuals** (`<img>` / `<video controls preload="metadata">`) when the decision involves UI, art, motion, or layouts.
   - **Links to full raw evidence / GitHub file / unlisted Gist URL** whenever deeper context or source proof exists.
   - **Radio buttons** (`input[type="radio"]`) with one recommended option clearly marked.
   - **Always a custom text box** (`textarea[data-custom]`) directly underneath so the user can override, combine, or write freeform feedback.
4. **3-layer auto-save on every click & keystroke (debounced ~150 ms + `beforeunload`):**
   - **Layer 1 (`localStorage`):** saves immediately with a live timestamped status (`Auto-saved · HH:MM:SS`).
   - **Layer 2 (URL hash `#a=<base64-json>` via `history.replaceState`):** keeps answers attached to the URL when copied or bookmarked (skip if >30 KB).
   - **Layer 3 (Direct disk file via `window.showSaveFilePicker`):** `Auto-save to Disk File…` button lets the user pick a `.json` file once so every edit writes straight to disk for agents to read directly (graceful message if browser lacks the API).
   - Restores from URL hash first, then `localStorage`.
5. **Fixed bottom action bar:** `Copy Answers as Markdown` (formats crisp `- **<Title>:** <pick> — *<custom>*` bullets), `Auto-save to Disk File…`, `Download JSON`, `Reset`, and live save status.
6. **Delivery:** Open in a background cmux browser tab when in cmux (`cmux browser open "file://..." --workspace <ws> --window <win> --focus false`), verify `document.title` and every `<img>` (`complete && naturalWidth > 0`) via `eval`, and share the absolute `file://` path in chat. Never steal focus.

## Reading Answers Back
- Accept pasted Markdown from `Copy Answers as Markdown`, downloaded JSON, or the linked disk JSON file directly.
- Record each confirmed decision in its owning brief/bead before steering lanes.
