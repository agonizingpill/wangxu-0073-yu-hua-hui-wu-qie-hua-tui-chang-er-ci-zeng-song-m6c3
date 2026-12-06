"""保证从 backend/ 目录运行 pytest 时可以导入 domain 与 core 包。

同时为仅导入路由/应用模块提供最小环境变量（不会发起任何数据库连接；
需要数据库的端到端流程由 docker compose 环境覆盖）。
"""
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu:test-only@127.0.0.1:18152/wangxu")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0073-test")
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-at-least-32-characters-long-0123456789")
