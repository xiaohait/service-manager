"""python3 -m service_manager 入口（run.sh 调用）。"""
from .app import main

if __name__ == "__main__":
    raise SystemExit(main())
