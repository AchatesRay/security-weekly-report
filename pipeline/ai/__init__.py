"""AI 增强段公共入口。

用法::

    from pipeline.ai import load_ai_config, run_sidecar, rewrite_summaries
"""

from .client import AIError, chat_json, test_connection
from .config import (DEFAULT_AI_CONFIG, TASK_LABELS, TASK_NAMES,
                     effective_mode, load_ai_config, public_config)
from .tasks import build_digest, rewrite_summaries, run_sidecar
from .status import public_status

__all__ = [
    "AIError", "DEFAULT_AI_CONFIG", "TASK_LABELS", "TASK_NAMES",
    "build_digest", "chat_json", "effective_mode", "load_ai_config",
    "public_config", "public_status", "rewrite_summaries", "run_sidecar",
    "test_connection",
]
