"""Where the program's own files and its cache live, from source or packaged."""
import sys
from pathlib import Path

PACKAGED = getattr(sys, 'frozen', False)  # set by PyInstaller

# read-only files shipped with the program (the web page)
APP_DIR = Path(sys._MEIPASS) if PACKAGED else Path(__file__).resolve().parent.parent
# a packaged program unpacks to a temporary folder, so its cache goes to the user's home
CACHE_DIR = (Path.home() / '.walking_planner' if PACKAGED else APP_DIR) / 'cache'
