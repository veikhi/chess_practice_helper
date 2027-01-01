"""'Is there a newer version?' - compares config.VERSION with the latest release of a GitHub repository.

Uses the /releases/latest redirect (no API key, not subject to the REST API's 60-requests-an-hour limit).
It only *tells* you and opens the download page; it never replaces files by itself."""
import re
import urllib.error
import urllib.request

UA = {"User-Agent": "chess-practice-helper"}


def _nums(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def is_newer(latest, current):
    return _nums(latest) > _nums(current)


def latest_release(repo, timeout=15):
    """-> (tag, page url) of the newest release of 'owner/name', or raises RuntimeError with a readable reason."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise RuntimeError("Enter the GitHub repository as owner/name (for example yourname/chess-practice-helper).")
    try:
        req = urllib.request.Request(f"https://github.com/{repo}/releases/latest", headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            url = r.geturl()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Repository '{repo}' wasn't found on GitHub (is it public, and spelled owner/name?)." if e.code == 404
                           else f"GitHub answered with an error ({e.code}).") from e
    except Exception as e:
        raise RuntimeError(f"Couldn't reach GitHub: {e}") from e
    tag = url.rstrip("/").rsplit("/", 1)[-1]
    if "/releases/tag/" not in url or not re.search(r"\d", tag):
        raise RuntimeError(f"{repo} has no releases yet.")
    return tag, url


def check(repo, current):
    """-> (state, message, url): state is 'newer', 'current' or 'error'."""
    try:
        tag, url = latest_release(repo)
    except RuntimeError as e:
        return "error", str(e), ""
    if is_newer(tag, current):
        return "newer", f"Version {tag.lstrip('v')} is available (you have {current}).", url
    return "current", f"You're up to date (version {current}).", url
