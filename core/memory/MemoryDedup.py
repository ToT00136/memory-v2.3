"""Conservative surface-level duplicate key normalization."""
import re
import unicodedata


def fact_key(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    value = re.sub(r"(?:我)?(?:现在)?(?:正在|在)(?:学习|学)", "学习", value)
    value = re.sub(r"\s+", "", value)
    return re.sub(r"[。！？!?.,，；;：:、]+$", "", value)
