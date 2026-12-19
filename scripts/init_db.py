"""Initialize the selected SQLite file or Neon database."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import db

if __name__ == "__main__":
    print(f"数据库就绪：{db.init_db()}")
