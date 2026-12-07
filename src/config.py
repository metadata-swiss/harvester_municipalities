import os
from datetime import date

SOURCE_SNAPSHOT_URL = "https://www.agvchapp.bfs.admin.ch/api/communes/snapshot"
SOURCE_MUTATIONS_URL = "https://www.agvchapp.bfs.admin.ch/api/communes/mutations"

ORGANIZATION_ID = "CH1"
CODE_MAX_LENGTH = 6
HISTORY_VERSION = "1.0.0"
SUPERSEDED_STATUS = "Superseded"
NAME_LANGUAGES = ("de", "fr", "it")
TIMEZONE = "Europe/Zurich"

I14Y_USER_AGENT = "I14Y Municipalities Harvester (contact: i14y@bfs.admin.ch)"

DEBUG_LOCAL_TEST = os.environ.get("DEBUG_LOCAL_TEST", "false") == "true"
PROXIES = {"http": "http://proxy-bvcol.admin.ch:8080", "https": "http://proxy-bvcol.admin.ch:8080"}

LOG_FILE = "harvest_log.txt"
OUTPUT_DIR = "output"

# --- Provisional (business review) ---
SNAPSHOT_MONTHS = (1, 4, 7, 10)
CATCH_UP_START = date(2000, 1, 1)
PUBLISH_REGISTRATION_STATUS = "Recorded"
PUBLISH_LEVEL = "Public"
# A larger change in the municipality count from one quarter to the next is taken as a source error.
MAX_LIST_CHANGE_RATIO = 0.10
SNAPSHOT_IDENTIFIER = "DV_GDE_SNAP"
HISTORY_IDENTIFIER = "DV_GDE_HIST"
CODE_BFS_ANNOTATION = "CODE_BFS"
EXT_RESOURCE_URI = "https://ld.admin.ch/municipality/version/{historical_code}"
