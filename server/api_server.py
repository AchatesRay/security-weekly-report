#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公网收藏/标注 API 服务（生产 8093）。

只暴露：
  * ``/bookmarks`` 与 ``/favicon.ico``
  * ``/api/favorites*``（含图片与导出）
  * ``/api/annotations*``（含导出）
  * ``/api/ai_feedback``（只追加反馈）

配置编辑、管道触发、报告静态文件仍由 ``config_server.py`` 在本机使用；
两者共用同一套存储、认证与同源写保护实现，避免复制业务逻辑。
"""

import argparse
import sys
from pathlib import Path

# 以脚本方式启动时，server/ 目录就是模块搜索目录
SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import config_server as base  # noqa: E402


class PublicAPIHandler(base.ConfigHandler):
    """公开模式：配置/管道/报告静态文件一律 404。"""

    public_only = True


class PublicAPIServer(base.ConfigHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    parser = argparse.ArgumentParser(description="收藏/标注 API 服务（公网精简入口）")
    parser.add_argument("--project-dir", default=None,
                        help="项目根目录路径（默认自动检测）")
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址（默认 127.0.0.1，置于反向代理之后）")
    parser.add_argument("port", nargs="?", default=8093, type=int,
                        help="监听端口（默认 8093）")
    args = parser.parse_args()

    base._init_paths(args.project_dir)
    base.configure_auth()

    if base._AUTH_ENABLED:
        print(f"[API] Basic Auth 已启用（用户: {base._CONFIG_USER}）")
    else:
        print("[API] 未启用 Basic Auth（生产由前置 hub-auth 负责认证）")

    server = PublicAPIServer((args.host, args.port), PublicAPIHandler)
    print(f"[API] 监听地址: {args.host}:{args.port}")
    print(f"[API] 项目目录: {base._PROJECT_DIR}")
    print("[API] 路由: /bookmarks, /favicon.ico, /api/favorites*, /api/annotations*, /api/ai_feedback")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[API] 已停止")
        server.server_close()


if __name__ == "__main__":
    main()
