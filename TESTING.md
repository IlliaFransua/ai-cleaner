# Testing AI-Cleaner

> Українська версія: [translations/uk/TESTING.md](translations/uk/TESTING.md)

All tests are isolated — your real files are never touched.

## 1. Live `agy` Rehearsal (`/tmp` Sandbox)

```bash
cd ~/ai-cleaner
python3 demo_sandbox.py --dir /tmp/ai-cleaner-try   # create realistic demo chaos
./start.sh /tmp/ai-cleaner-try                      # launch agy (auto-starts Wave 1)
```

Then inside the `agy` chat:
* Review the short summary for `Projects/`, `_TO_SORT/`, and `_REVIEW_TRASH/`.
* Reply **"Yes"** and confirm execution.
* Inspect the result in Finder: `open /tmp/ai-cleaner-try`.
* To test rollback, reply **"Rollback"** in the chat.
* Remove the demo folder manually when done: `rm -rf /tmp/ai-cleaner-try`.

## 2. Automated Checks (~2 seconds)

```bash
# End-to-end check (scan -> inspect -> dry-run -> execute -> rollback), auto-cleans /tmp
python3 demo_sandbox.py --self-check

# Unit tests (safety hook, scanner, inspector, executor, rollback)
python3 -m unittest discover -s tests -v
```

## 3. Launch `agy` Without Auto-Start

```bash
./start.sh --no-auto /tmp/ai-cleaner-try
```
