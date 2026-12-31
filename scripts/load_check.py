"""
Small concurrent availability/latency check, not a stress test.

Usage:
    python scripts/load_check.py http://localhost:5000/health
"""
import concurrent.futures
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


REQUEST_COUNT = 20
REQUEST_TIMEOUT_SECONDS = 10


def hit(url):
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        status = f"ERROR: {error}"
    return status, time.perf_counter() - started


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("Usage: python scripts/load_check.py <http(s)-url>")
        return 2

    url = argv[0]
    parsed_url = urlparse(url)
    if parsed_url.scheme not in {'http', 'https'} or not parsed_url.netloc:
        print("Usage: python scripts/load_check.py <http(s)-url>")
        return 2

    print(f"Sending {REQUEST_COUNT} concurrent requests...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=REQUEST_COUNT) as executor:
        results = list(executor.map(hit, [url] * REQUEST_COUNT))

    statuses = [status for status, _ in results]
    elapsed = [duration for _, duration in results]
    succeeded = statuses.count(200)
    print(f"Success (200): {succeeded}/{REQUEST_COUNT}")
    print(f"Average latency: {sum(elapsed) / len(elapsed):.3f}s")
    print(f"Maximum latency: {max(elapsed):.3f}s")

    failures = [status for status in statuses if status != 200]
    if failures:
        print("Non-200 responses:", failures)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
