"""Inference Server: classifies text or writes chat answers with a local Model Version.

The customer's firewall allows only our Model Hub domain, so this package never lets
Hugging Face libraries go online. The switches are set here, before any of them is
imported, because huggingface_hub reads them once at import time.
"""

import os

os.environ["HF_HUB_OFFLINE"] = "1"  # no downloads, no update checks against huggingface.co
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
