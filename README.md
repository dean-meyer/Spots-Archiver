# spots_archiver — Faculty Page Archiver

A python command-line tool to archive all files from static faculty pages on
`spots.augusta.edu` before the domain is decommissioned. Downloads everything
linked on each page — videos, PDFs, images, documents — no configuration needed.

---
## Requirements
- Python 3.8+
- Requests library
- Beautifulsoup4 library
- If you want you can just install the required packages with `pip install -r requirements.txt` if you've downloaded the file
---

## Quick Start
```bash
# Install dependencies
pip install -r requirements.txt

# Archive Dr. Hauger's page
python spots_archiver.py https://spots.augusta.edu/jhauger/

# Archive a different faculty member
python spots_archiver.py https://spots.augusta.edu/otherfacultymemberhere/
```
---
## All Options
| Flag | Default | Description |
|------|---------|-------------|
| `--output-dir DIR` | `./archive/<slug>` | Where to save files |
| `--workers N` | `4` | Parallel download threads |
| `--dry-run` | off | List discovered files without downloading |
| `--resume / --no-resume` | resume on | Skip already-downloaded files |
| `--log-file FILE` | `<output>/archive.log` | Custom log file path |
| `-v / --verbose` | off | Show per-file download progress |
---

## Usage Examples
```bash
# Dry run — see what would be downloaded, no files written
python spots_archiver.py https://spots.augusta.edu/jhauger/ --dry-run

# Faster download with 8 parallel workers
python spots_archiver.py https://spots.augusta.edu/jhauger/ --workers 8

# Save to a specific folder
python spots_archiver.py https://spots.augusta.edu/jhauger/ --output-dir /mnt/backup/hauger

# Resume an interrupted download (this is the default behaviour)
python spots_archiver.py https://spots.augusta.edu/jhauger/
# ...interrupted...
python spots_archiver.py https://spots.augusta.edu/jhauger/   # picks up where it left off

# Show real-time progress bars per file
python spots_archiver.py https://spots.augusta.edu/jhauger/ --verbose

# Archive another faculty member's page
python spots_archiver.py https://spots.augusta.edu/jsmith/ --output-dir /mnt/backup/jsmith
```

---
## Output Structure

Files are organised into subfolders named after the page they were linked from.

```
archive/
└── jhauger/
    ├── archive.log
    ├── index.html                          ← root index page
    ├── ElectronicsArduino.htm
    ├── PHYS 1111 Stuff.htm
    ├── PHYS 1111 Lab.htm
    ├── ... (other HTML pages)
    ├── ElectronicsArduino/
    │   ├── Episode 1 Digital Output.mp4
    │   ├── Episode 2 Double Blink.mp4
    │   └── ... (54 more videos)
    ├── PHYS 1111 Stuff/
    │   └── PHYS 1112 Force Vector from WarmUp.mp4
    ├── PHYS3011/
    │   ├── BJT_EbersMoll1.mp4
    │   └── ... (15 more videos)
    └── ... (other sections)
```

---
## What This Does:
- **Downloads everything** — Videos, PDFs, images, or any other file hosted on the page are downloaded
- **Organised by section** — Files are grouped into folders the same as they were on the spots page
- **Recursive crawl** — Follows all internal links within the page directory
- **Parallel downloads** — Configurable worker threads for speed (See notes)
- **Resume support** — Uses HTTP Range requests to allow for resuming interrupted downloads
- **Dry run mode** — Lets you preview what would be downloading to make sure it's what you expect
- **Detailed logging** — Log saved of what was done
---

## Notes
- The tool intentionally scopes crawling to the faculty's subdirectory
  (e.g. `/jhauger/`) and will not follow links to other domains or unrelated paths.
  I don't IT or someone else at the University to yell at me about downloading everything willy nilly.
- Large files will take significant time depending on network speed. Run with `--dry-run` first to get a 
  full file list  before committing to the download.
- If the university server is slow or returns errors, reduce `--workers` to avoid overwhelming it. I've 
  tested at up to 16 workers without getting throttled by the University so far. Your mileage may vary...
