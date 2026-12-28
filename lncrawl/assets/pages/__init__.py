from pathlib import Path

PAGES_DIR = Path(__file__).parent


def loading_page() -> Path:
    """
    Returns the path to the page that the desktop app shows while its server starts.
    """
    return PAGES_DIR / "loading.html"
