import logging
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
# HTTPX includes complete outbound URLs in its request summaries.
logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger("quarry")
