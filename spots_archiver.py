import argparse
import logging
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup


# Configurations
DEFAULT_PAGE_EXTS  = {"htm", "html"}
DEFAULT_WORKERS    = 4 #Default nubmer of workers/parallel downloads. Configurable via CLI at run
CHUNK_SIZE         = 1024 * 1024 #1 MB chunks for the download streams
REQUEST_TIMEOUT    = 30 # How long before just giving up on a request
RETRY_ATTEMPTS     = 3 # Retry 3 times before just erroring and moving on
RETRY_DELAY        = 5 # How long between retries

# Set a UA string to help avoid being blocked for scraping (hopefully at least...)
SESSION_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

# Helper functions
def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(SESSION_HEADERS)
    return s

def normalize_url(url: str) -> str:
    #Ensure URL has a scheme and strip fragments.
    url = url.split("#")[0]
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url

def url_to_local_path(base_url: str, file_url: str, output_dir: Path) -> Path:
    # Convert a remote URL to a local path rooted at output_dir, mirrors the spots page directory structure.
    parsed_base = urllib.parse.urlparse(base_url)
    parsed_file = urllib.parse.urlparse(file_url)

    # Strip leading slash and decode percent-encoding for path components
    rel = parsed_file.path.lstrip("/")
    rel_decoded = urllib.parse.unquote(rel)
    return output_dir / rel_decoded


def url_to_local_path_by_page(
    root_url: str, file_url: str, source_page_url: str, output_dir: Path
) -> Path:
    
    # Place the file in a subfolder named after the source page (without extension), unless the file already lives in a 
    # subdirectory relative to the root. In that case we preserve the server directory structure.
    root_path  = urllib.parse.urlparse(root_url).path.rstrip("/") + "/"
    file_path  = urllib.parse.urlparse(file_url).path
    page_path  = urllib.parse.urlparse(source_page_url).path

    # Relative path of the file from the faculty root
    rel_file = file_path[len(root_path):]
    rel_file_decoded = urllib.parse.unquote(rel_file)

    # If the file is already one level deeper than root, we preserve that structure
    if "/" in rel_file_decoded:
        return output_dir / rel_file_decoded

    # If we find a flat file, we put it in a page named after the source page
    page_stem = Path(urllib.parse.unquote(page_path)).stem
    if page_stem in ("", "/", "index"):
        # Sometime we have a file linked from the root index, so no subfolder needed
        return output_dir / rel_file_decoded

    return output_dir / page_stem / rel_file_decoded


def ext(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    return Path(urllib.parse.unquote(path)).suffix.lstrip(".").lower()


def is_video(url: str, video_exts: set) -> bool:
    return ext(url) in video_exts


def is_page(url: str) -> bool:
    e = ext(url)
    return e in DEFAULT_PAGE_EXTS or e == ""


def same_origin(url: str, base: str) -> bool:
    """True if url is on the same host as base."""
    return urllib.parse.urlparse(url).netloc == urllib.parse.urlparse(base).netloc


def same_faculty(url: str, base: str) -> bool:
    """
    True if url starts with the same path prefix as base.
    Keeps crawl scoped to a single faculty's directory.
    """
    base_path = urllib.parse.urlparse(base).path.rstrip("/") + "/"
    url_path  = urllib.parse.urlparse(url).path
    return url_path.startswith(base_path)


# Crawler
class SpotsCrawler:
    def __init__(
        self,
        root_url: str,
        session: requests.Session,
        logger: Optional[logging.Logger] = None,
    ):
        self.root_url    = root_url.rstrip("/") + "/"
        self.session     = session
        self.log         = logger or logging.getLogger(__name__)

        self.visited_pages: set  = set()
        self.files_to_download: list = []   # list of (remote_url, label, source_page_url)
        self.pages_to_download: list = []   # list of remote_url for HTML pages

    def crawl(self):
        self.log.info(f"Starting crawl from {self.root_url}")
        self._crawl_page(self.root_url)
        self.log.info(
            f"Crawl complete. "
            f"Pages found: {len(self.visited_pages)}, "
            f"Files found: {len(self.files_to_download)}"
        )

    def _crawl_page(self, page_url: str):
        if page_url in self.visited_pages:
            return
        self.visited_pages.add(page_url)
        self.pages_to_download.append(page_url)

        self.log.debug(f"Fetching page: {page_url}")
        try:
            resp = self.session.get(page_url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
        except requests.RequestException as e:
            self.log.warning(f"Could not fetch {page_url}: {e}")
            return

        soup = BeautifulSoup(resp.text, "html.parser")

        for tag in soup.find_all(["a", "source", "video", "iframe"]):
            href = tag.get("href") or tag.get("src") or ""
            if not href or href.startswith(("mailto:", "javascript:")):
                continue

            abs_url = urllib.parse.urljoin(page_url, href).split("?")[0].split("#")[0]

            if not same_faculty(abs_url, self.root_url):
                continue

            file_ext = ext(abs_url)

            if is_page(abs_url):
                self._crawl_page(abs_url)
            elif file_ext:
                label = tag.get_text(strip=True) or Path(urllib.parse.unquote(abs_url)).name
                self.files_to_download.append((abs_url, label, page_url))
                self.log.debug(f"  File: {abs_url}")

# Downloader
def download_file(
    remote_url: str,
    local_path: Path,
    session: requests.Session,
    resume: bool = True,
    verbose: bool = False,
    logger: Optional[logging.Logger] = None,
) -> dict:
    # Download a single file. Returns a result dict with status and details. Supports resume (Range requests) and retries.
    log = logger or logging.getLogger(__name__)
    local_path.parent.mkdir(parents=True, exist_ok=True)

    existing_size = local_path.stat().st_size if local_path.exists() else 0

    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            headers = {}
            mode = "wb"
            start_byte = 0

            if resume and existing_size > 0:
                headers["Range"] = f"bytes={existing_size}-"
                mode = "ab"
                start_byte = existing_size

            resp = session.get(
                remote_url, headers=headers, stream=True, timeout=REQUEST_TIMEOUT
            )

            # If server doesn't support range requets then fall back to full download
            if resp.status_code == 416:
                # Already fully downloaded
                log.info(f"  Already complete: {local_path.name}")
                return {"url": remote_url, "path": local_path, "status": "skipped"}

            if resp.status_code == 206:
                pass  # Resuming
            elif resp.status_code == 200:
                # Server sent full file; restart
                mode = "wb"
                start_byte = 0
                existing_size = 0
            else:
                resp.raise_for_status()

            total = int(resp.headers.get("Content-Length", 0)) + start_byte
            downloaded = start_byte
            t0 = time.time()

            with open(local_path, mode) as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if chunk:
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if verbose and total:
                            pct = downloaded / total * 100
                            speed = downloaded / max(time.time() - t0, 0.001) / 1024**2
                            print(
                                f"\r  {local_path.name}: "
                                f"{pct:.1f}% ({speed:.1f} MB/s)   ",
                                end="", flush=True,
                            )

            if verbose:
                print()

            elapsed = time.time() - t0
            size_mb = downloaded / 1024**2
            log.info(
                f"  Downloaded {local_path.name} "
                f"({size_mb:.1f} MB in {elapsed:.1f}s)"
            )
            return {"url": remote_url, "path": local_path, "status": "ok", "size": downloaded}

        except requests.RequestException as e:
            log.warning(f"  Attempt {attempt}/{RETRY_ATTEMPTS} failed for {remote_url}: {e}")
            if attempt < RETRY_ATTEMPTS:
                time.sleep(RETRY_DELAY)
            else:
                log.error(f"  Giving up on {remote_url}")
                return {"url": remote_url, "path": local_path, "status": "error", "error": str(e)}


def download_html(
    remote_url: str,
    local_path: Path,
    session: requests.Session,
    logger: Optional[logging.Logger] = None,
) -> bool:
    """Save an HTML page to disk."""
    log = logger or logging.getLogger(__name__)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        resp = session.get(remote_url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        local_path.write_bytes(resp.content)
        log.debug(f"  Saved page: {local_path}")
        return True
    except requests.RequestException as e:
        log.warning(f"  Could not save page {remote_url}: {e}")
        return False


# Orchestrator
def archive(
    root_url: str,
    output_dir: Path,
    workers: int = DEFAULT_WORKERS,
    dry_run: bool = False,
    resume: bool = True,
    verbose: bool = False,
    log_file: Optional[Path] = None,
):
    # Logging setup
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_file or output_dir / "archive.log"

    handlers = [logging.StreamHandler(sys.stdout)]
    if not dry_run:
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))

    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )
    log = logging.getLogger("spots_archiver")

    root_url = normalize_url(root_url)
    log.info("=" * 60)
    log.info(f"spots_archiver starting")
    log.info(f"Root URL  : {root_url}")
    log.info(f"Output    : {output_dir}")
    log.info(f"Workers   : {workers}")
    log.info(f"Resume    : {resume}")
    log.info(f"Dry run   : {dry_run}")
    log.info("=" * 60)

    session = make_session()

    # Crawl
    crawler = SpotsCrawler(
        root_url=root_url,
        session=session,
        logger=log,
    )
    crawler.crawl()

    # Dedupe
    seen = set()
    unique_files = []
    for url, label, source_page in crawler.files_to_download:
        if url not in seen:
            seen.add(url)
            unique_files.append((url, label, source_page))

    log.info(f"\nDiscovered {len(crawler.visited_pages)} HTML page(s)")
    log.info(f"Discovered {len(unique_files)} file(s) to download\n")

    if dry_run:
        log.info("DRY RUN — no files will be downloaded.\n")
        log.info("Pages:")
        for p in sorted(crawler.visited_pages):
            log.info(f"  {p}")
        log.info("\nFiles:")
        for url, label, source_page in unique_files:
            local = url_to_local_path_by_page(root_url, url, source_page, output_dir)
            size_info = ""
            if local.exists():
                size_info = f"  [already exists, {local.stat().st_size/1024**2:.1f} MB]"
            log.info(f"  {label}\n    → {local.relative_to(output_dir)}{size_info}")
        return

    # Save HTML pages
    log.info("Saving HTML pages...")
    for page_url in crawler.pages_to_download:
        local = url_to_local_path(root_url, page_url, output_dir)
        if local.suffix == "":
            local = local / "index.html"
        download_html(page_url, local, session, log)

    # Download files
    log.info(f"\nDownloading {len(unique_files)} file(s) with {workers} worker(s)...\n")

    results = {"ok": 0, "skipped": 0, "error": 0}
    total_bytes = 0

    def task(args):
        url, label, source_page = args
        local = url_to_local_path_by_page(root_url, url, source_page, output_dir)

        # Resume check, for if file exists and server says it's done
        if resume and local.exists() and local.stat().st_size > 0:
            # Check Content-Length
            try:
                head = session.head(url, timeout=10)
                remote_size = int(head.headers.get("Content-Length", 0))
                if remote_size > 0 and local.stat().st_size >= remote_size:
                    log.info(f"  Skipping (complete): {local.name}")
                    return {"url": url, "path": local, "status": "skipped"}
            except Exception:
                pass  # Just download normally if HEAD failed

        log.info(f"  Downloading: {label}")
        return download_file(url, local, session, resume=resume, verbose=verbose, logger=log)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(task, item): item for item in unique_files}
        for future in as_completed(futures):
            result = future.result()
            status = result.get("status", "error")
            results[status] = results.get(status, 0) + 1
            if status == "ok":
                total_bytes += result.get("size", 0)

    # Summary for the log
    log.info("\n" + "=" * 60)
    log.info("Archive complete.")
    log.info(f"  Downloaded : {results['ok']} file(s)  ({total_bytes/1024**2:.1f} MB)")
    log.info(f"  Skipped    : {results['skipped']} file(s) (already present)")
    log.info(f"  Errors     : {results['error']} file(s)")
    log.info(f"  Output     : {output_dir.resolve()}")
    log.info(f"  Log        : {log_path.resolve()}")
    log.info("=" * 60)


# CLI arts
def parse_args():
    parser = argparse.ArgumentParser(
        description="Archive faculty video pages from spots.augusta.edu",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("url", help="Root URL of the faculty page to archive")
    parser.add_argument(
        "--output-dir", "-o", default=None,
        help="Destination directory (default: ./archive/<faculty-slug>)",
    )
    parser.add_argument(
        "--workers", "-w", type=int, default=DEFAULT_WORKERS,
        help=f"Parallel download threads (default: {DEFAULT_WORKERS})",
    )
    parser.add_argument("--dry-run", action="store_true", help="List files without downloading")
    parser.add_argument(
        "--resume", dest="resume", action="store_true", default=True,
        help="Skip already-downloaded files (default: on)",
    )
    parser.add_argument("--no-resume", dest="resume", action="store_false",
                        help="Re-download all files")
    parser.add_argument("--log-file", default=None, help="Path for log file")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    return parser.parse_args()


def main():
    args = parse_args()

    # Build our output directory
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        slug = urllib.parse.urlparse(normalize_url(args.url)).path.strip("/").replace("/", "_")
        slug = re.sub(r"[^\w\-]", "_", slug) or "archive"
        output_dir = Path("archive") / slug

    log_file = Path(args.log_file) if args.log_file else None

    archive(
        root_url=args.url,
        output_dir=output_dir,
        workers=args.workers,
        dry_run=args.dry_run,
        resume=args.resume,
        verbose=args.verbose,
        log_file=log_file,
    )

if __name__ == "__main__":
    main()