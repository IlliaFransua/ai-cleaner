# AI-Cleaner

> Українська версія: [translations/uk/README.md](translations/uk/README.md)

Automatic, safe cleanup for chaotic macOS folders (`~/` or any external drive in `/Volumes/...`) inside a single `agy` chat.

## How It Works

Everything inside the selected folder is organized into 3 clear folders (instantly, within the same drive):
* **`Projects/`** — recognized projects kept intact (web projects, design/video packages, and macOS bundles are never split).
* **`_TO_SORT/`** — uncertain items grouped by month for fast visual review in Finder.
* **`_REVIEW_TRASH/`** — strictly safe clutter and regenerable caches only.

**Wave-based cleanup:** large drives or `~/` are cleaned in stages (caches, duplicates, and clear projects first, then remaining folders). After each step, `agy` tells you whether to run the next wave (**"Next wave"**) or stop.

## Before You Start (Safety & Notes)

* **Zero automatic deletions:** `rm` is blocked at the hook level; clutter goes to `_REVIEW_TRASH/` for manual removal to Trash.
* **Full control:** every move runs a preview check (no disk changes) and asks for your confirmation first; you can revert anytime (**"Rollback"**).
* **Privacy:** `~/.ssh`, `~/.gnupg`, `Keychains`, `Mail`, `Messages`, `Safari`, and sensitive files (`.env`, passports, tax/bank docs, passwords) are excluded and never inspected.
* **Close active apps** (Adobe, browsers, Figma) before clearing their caches.
* On the first run, macOS will ask for Terminal folder access — click **Allow**.

## Quick Start

Requires: macOS, built-in `python3`, and `agy` CLI. Clone the repository **once** — never copy it onto external drives or target folders.

```bash
git clone https://github.com/IlliaFransua/ai-cleaner.git ~/ai-cleaner
cd ~/ai-cleaner
```

Pick one folder or drive to organize (nothing stays running in the background):

```bash
./start.sh                 # interactive menu (~ or drives in /Volumes/)
./start.sh ~               # home folder (~/ai-cleaner itself is ignored)
./start.sh /Volumes/DISK   # external drive (repo is never copied to it)
```

Everything else happens in the `agy` chat:
1. `agy` automatically scans the folder and shows a short summary across the 3 folders — reply **"Yes"** (or state adjustments) and confirm execution.
2. Follow `agy`'s prompt to run **"Next wave"** if folders remain, or **"Rollback"** to restore moved files.
3. Finally, review **`_TO_SORT/`** in Finder and manually move **`_REVIEW_TRASH/`** to Trash.

---

Safe `/tmp` demo and automated tests: [TESTING.md](TESTING.md).
