"""管道工具函数 — 路径解析、原子写入、预压缩、密钥加载、安全 URL 校验

路径约定（2026-09-29 修复）：
    本模块内所有目录常量均由 PROJECT_ROOT 推导为**绝对路径**，不再依赖
    当前工作目录。此前各步骤模块大量使用 Path("data") 之类的相对路径，
    一旦从其他目录启动进程，数据会写到错误位置甚至在其他盘符根目录下
    创建 data/、config/ 目录。
"""

import gzip
import ipaddress
import json
import os
import re
from contextlib import contextmanager
import socket
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

# pipeline/utils/__init__.py -> pipeline/utils -> pipeline -> 项目根
PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = PROJECT_ROOT / "data"
CONFIG_DIR = PROJECT_ROOT / "config"
REPORTS_DIR = PROJECT_ROOT / "reports"
TEMPLATES_DIR = PROJECT_ROOT / "templates"

SECRETS_PATH = CONFIG_DIR / "secrets.json"
SETTINGS_PATH = CONFIG_DIR / "settings.json"
SOURCES_PATH = CONFIG_DIR / "source_config.yaml"
SCORING_CONFIG_PATH = CONFIG_DIR / "scoring_keywords.json"
CATEGORIES_PATH = CONFIG_DIR / "categories.json"

# 跨轮持久状态目录（data/ 下但**不在** INTERMEDIATE_FILES 里，开跑不会被清空）：
# feed_cache/ 条件请求复用、published_ledger.json 跨周去重、
# translate_cache.json 译文复用（避免重跑重复消耗翻译额度）。
STATE_DIR = DATA_DIR / "state"
TRANSLATE_CACHE_PATH = STATE_DIR / "translate_cache.json"
PIPELINE_LOCK_PATH = STATE_DIR / "pipeline.lock"

# AI 增强段的跨轮状态（同样不在 INTERMEDIATE_FILES 里）：
# 结果缓存、当日用量、审计流水、人工反馈与最近一次运行状态。
AI_CACHE_PATH = STATE_DIR / "ai_cache.json"
AI_USAGE_PATH = STATE_DIR / "ai_usage.json"
AI_AUDIT_PATH = STATE_DIR / "ai_audit.jsonl"
AI_FEEDBACK_PATH = STATE_DIR / "ai_feedback.jsonl"
AI_STATUS_PATH = STATE_DIR / "ai_status.json"
# 运行账本：当前一轮的进行中快照、最近一次完成记录、历史流水。
AI_RUN_CURRENT_PATH = STATE_DIR / "ai_run_current.json"
AI_RUN_LATEST_PATH = STATE_DIR / "ai_run_latest.json"
AI_RUNS_PATH = STATE_DIR / "ai_runs.jsonl"
AI_DIR = STATE_DIR / "ai"


class PipelineLockedError(RuntimeError):
    """已有管道进程持有运行锁时抛出。"""

    def __init__(self, holder: str = ""):
        self.holder = holder
        detail = f"（持有者 {holder}）" if holder else ""
        super().__init__(f"另一管道正在运行{detail}")


@contextmanager
def pipeline_lock():
    """跨进程管道互斥锁（数据目录级）。

    管道会清空并重写 data/ 下的全部中间文件，两个进程并发跑会互相覆盖，
    最终可能“报告读到的输入 ≠ 落盘输入”（见 audit.input_changed_during_report）。
    后台按钮、定时任务、手工命令都可能同时触发，因此必须跨进程互斥。

    用操作系统文件锁（POSIX flock / Windows msvcrt.locking），进程崩溃退出时
    锁由内核自动释放，不会留下“死锁文件”。锁冲突时抛 PipelineLockedError，
    调用方应打印原因并返回非 0 退出码，避免定时任务误判成功。
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    f = open(PIPELINE_LOCK_PATH, "a+", encoding="utf-8")
    locked = False
    try:
        # Windows 的 msvcrt.locking 从当前文件位置开始锁；POSIX flock 不关心位置。
        if f.tell() == 0:
            f.write(" ")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            try:
                f.seek(0)
                holder = f.read().strip()
            except OSError:
                holder = ""
            raise PipelineLockedError(holder) from None

        f.seek(0)
        f.truncate()
        f.write(
            f"pid={os.getpid()} host={socket.gethostname()} "
            f"started={datetime.now(timezone.utc).isoformat()}\n"
        )
        f.flush()
        yield
    finally:
        if locked:
            try:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        f.close()


def load_secrets() -> dict:
    """从 config/secrets.json 加载 API 密钥，文件不存在则返回空字典"""
    if SECRETS_PATH.exists():
        try:
            with open(SECRETS_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def atomic_write(path: str | Path, data: Any, **json_kwargs):
    """原子写入 JSON 文件：先写临时文件，再 rename 覆盖目标路径。

    管道各阶段共享中间数据文件，普通写入若在写入中途崩溃会导致
    JSON 截断/损坏。本函数确保写入要么完全成功，要么完全不改变目标文件。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, **json_kwargs)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: str | Path, text: str, encoding: str = "utf-8"):
    """原子写入文本文件（配置项保存走这条路径，避免半截文件）"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: str | Path, data: bytes):
    """原子写入二进制文件"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _precompress_enabled() -> bool:
    """是否生成 .gz 预压缩副本（配置项：config/settings.json → output.precompress）。

    2026-11-10 默认关闭：页面与数据由 Caddy 在传输层压缩，预压缩副本没人读，
    只会每周多出 8 个文件（约 2.4 MB）。缺省仍为 True，保证旧配置行为不变。
    """
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return bool((cfg.get("output") or {}).get("precompress", True))
    except Exception:
        return True


def precompress(path: Path, level: int = 6, remove_original: bool = False) -> Path | None:
    """为文件生成预压缩 .gz 版本，返回压缩文件路径（压缩后更大则跳过）。

    关闭预压缩时必须**删掉旧 .gz**：服务端会优先返回同名 .gz，留下上一轮的
    压缩副本会让浏览器一直拿到旧页面（实测 2026-11-11：模板改了但读者看到旧版）。
    """
    if not _precompress_enabled():
        stale = path.with_name(path.name + ".gz")
        if stale.exists():
            try:
                stale.unlink()
            except OSError:
                pass
        return None
    if not path.exists():
        return None
    gz_path = path.with_name(path.name + ".gz")
    raw = path.read_bytes()
    compressed = gzip.compress(raw, compresslevel=level)
    if len(compressed) >= len(raw):
        return None
    atomic_write_bytes(gz_path, compressed)
    if remove_original:
        path.unlink()
    return gz_path


# ── 时间解析（统一时区） ──────────────────────────────────────────

def parse_datetime_utc(value) -> datetime | None:
    """把各种来源的时间值解析为 **UTC 的无时区 datetime**，失败返回 None。

    存在的意义：修复“带时区的时间戳与无时区截止时间比较会抛异常、
    被 except 吞掉后导致过期过滤整体失效”的缺陷。所有时间在进入比较
    之前都先归一到 UTC 无时区表示，任何来源的格式都不会再绕过过滤。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        dt = None
        # 支持 2026-06-22T10:00:00Z / +08:00 / 无时区 等 ISO 形式
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            dt = None
        if dt is None:
            # 回退 RFC 822（RSS 常见：Mon, 22 Jun 2026 10:00:00 +0800）
            try:
                dt = parsedate_to_datetime(s)
            except (TypeError, ValueError):
                dt = None
        if dt is None:
            # 回退中文日期（国内站点常见：2026年10月12日）
            for fmt in ("%Y年%m月%d日", "%Y年%m月%d号"):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            # 回退英文月份日期（爬虫列表页常见：Oct 26, 2026 / 10 Dec. 2026）
            for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b. %Y",
                        "%d %B. %Y", "%d %b %Y", "%d %B %Y"):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            # 回退带时分的日期（国内论坛列表常见：2026-9-28 12:26，
            # 可能带前导符号「・」、月日不补零）
            m = re.search(
                r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?"
                r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?",
                s,
            )
            if m:
                try:
                    dt = datetime(
                        int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4) or 0), int(m.group(5) or 0),
                        int(m.group(6) or 0),
                    )
                except ValueError:
                    dt = None
        if dt is None:
            # 回退纯日期 2026-06-22
            try:
                dt = datetime.strptime(s[:10].strip(), "%Y-%m-%d")
            except ValueError:
                return None
    else:
        return None

    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def utc_now_naive() -> datetime:
    """当前 UTC 时间（无时区），与 parse_datetime_utc 的返回值可直接比较"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── 对外抓取的安全校验（防 SSRF） ──────────────────────────────────

ALLOWED_SCHEMES = frozenset({"http", "https"})
DEFAULT_MAX_BYTES = 5 * 1024 * 1024          # 单次响应体积上限 5MB
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 15.0


class UnsafeURLError(ValueError):
    """URL 未通过安全校验（协议不允许、指向内网/本机、无法解析等）"""


def _ip_is_internal(ip) -> bool:
    """判断 IP 是否属于不允许访问的范围（内网/回环/链路本地/保留段等）"""
    # is_global 对私有网段、回环、链路本地、保留、组播、未指定地址均返回 False；
    # 同时覆盖 IPv4 与 IPv6（含 ::ffff: 形式的 IPv4 映射地址）。
    return not ip.is_global


def _getaddrinfo_with_timeout(host: str, port: int, timeout: float | None):
    """在限定时间内完成 DNS 解析；超时抛 UnsafeURLError。

    系统 getaddrinfo 没有超时参数，坏域名或网络不可达时可能阻塞数十秒；
    这里把解析放到守护线程里等待，超时后主线程立即返回。
    """
    if timeout is None:
        return socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)

    result: dict[str, Any] = {}

    def _resolve() -> None:
        try:
            result["infos"] = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except BaseException as exc:  # noqa: BLE001 - 原样转交给调用方
            result["error"] = exc

    worker = threading.Thread(target=_resolve, name=f"dns-{host}", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise UnsafeURLError(f"域名解析超时 {host}（>{timeout:.1f}s）")
    if "error" in result:
        raise result["error"]
    return result.get("infos") or []


def validate_public_url(url: str, dns_timeout: float | None = None) -> str:
    """校验 URL 可以安全地对外抓取，返回规范化后的 URL。

    拒绝：
      - 非 http/https 协议（file://、gopher://、data: 等）
      - 缺少主机名
      - 主机是内网/回环/链路本地/保留地址（含 IPv4 字面量与域名解析结果）
      - URL 中携带用户名密码

    说明：此处对 DNS 解析结果做一次性校验，仍存在“解析后重绑定”的理论
    时间窗。对周报抓取场景，该风险可接受；如需彻底消除，需在连接层固定 IP。
    """
    if not url or not isinstance(url, str):
        raise UnsafeURLError("空 URL")

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURLError(f"协议不允许: {parsed.scheme or '(空)'}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URL 不允许携带凭据")

    host = parsed.hostname
    if not host:
        raise UnsafeURLError("缺少主机名")

    # 主机是 IP 字面量
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if _ip_is_internal(literal):
            raise UnsafeURLError(f"目标是内网/保留地址: {host}")
        return url.strip()

    # 域名：解析后逐个校验
    try:
        infos = _getaddrinfo_with_timeout(
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            dns_timeout,
        )
    except socket.gaierror as e:
        raise UnsafeURLError(f"域名解析失败 {host}: {e}") from e

    if not infos:
        raise UnsafeURLError(f"域名无解析结果: {host}")

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if _ip_is_internal(ip):
            raise UnsafeURLError(f"域名 {host} 解析到内网/保留地址 {addr}")

    return url.strip()


class SafeResponse:
    """safe_get 的结果对象（响应流已关闭，只保留必要字段）"""

    __slots__ = ("status_code", "headers", "text", "content", "url", "truncated")

    def __init__(self, status_code: int, headers: dict, text: str, url: str,
                 truncated: bool, content: bytes = b""):
        self.status_code = status_code
        self.headers = headers
        self.text = text
        # 原始字节：图片等二进制资源用 text 解码会损坏，必须保留原样
        self.content = content
        self.url = url
        self.truncated = truncated

    def header(self, name: str, default: str = "") -> str:
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return default


def _decode_body(body: bytes, content_type: str) -> str:
    """按响应声明的字符集解码，失败则回退 utf-8 替换"""
    charset = ""
    for part in content_type.split(";")[1:]:
        part = part.strip()
        if part.lower().startswith("charset="):
            charset = part.split("=", 1)[1].strip().strip('"\'')
            break
    for enc in ([charset] if charset else []) + ["utf-8", "gb18030", "latin-1"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def safe_get(url: str, *, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT,
             max_bytes: int = DEFAULT_MAX_BYTES, max_redirects: int = DEFAULT_MAX_REDIRECTS,
             total_timeout: float | None = None) -> SafeResponse:
    """带 SSRF 防护的 GET 请求。

    - 起始 URL 与**每一次重定向目标**都经 validate_public_url() 校验，
      防止通过跳转绕过内网限制
    - 响应体按 max_bytes 边读边截断，不会把超大响应整体读入内存
    - ``total_timeout`` 可选：整个请求（含 DNS、连接、重定向与逐块读取）的硬截止。
      httpx 的 connect timeout 是“每次连接尝试”的上限，遇到多地址不可达时
      仍可能累计到几十秒，因此这里再用守护线程兜一层真正的硬截止。
    """
    if total_timeout is None:
        return _safe_get_impl(
            url, headers=headers, timeout=timeout, max_bytes=max_bytes,
            max_redirects=max_redirects, total_timeout=None,
        )

    box: dict[str, Any] = {}

    def _run() -> None:
        try:
            box["value"] = _safe_get_impl(
                url, headers=headers, timeout=timeout, max_bytes=max_bytes,
                max_redirects=max_redirects, total_timeout=total_timeout,
            )
        except BaseException as exc:  # noqa: BLE001 - 原样转交给调用方
            box["error"] = exc

    worker = threading.Thread(target=_run, name="safe-get", daemon=True)
    worker.start()
    worker.join(total_timeout + 0.5)
    if worker.is_alive():
        raise TimeoutError(f"总超时 {total_timeout:.1f}s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _safe_get_impl(url: str, *, headers: dict | None = None, timeout: float = DEFAULT_TIMEOUT,
                   max_bytes: int = DEFAULT_MAX_BYTES, max_redirects: int = DEFAULT_MAX_REDIRECTS,
                   total_timeout: float | None = None) -> SafeResponse:
    import httpx

    deadline = time.monotonic() + total_timeout if total_timeout else None
    current = validate_public_url(url, dns_timeout=total_timeout or timeout)
    headers = headers or {}

    with httpx.Client(follow_redirects=False) as client:
        for _ in range(max_redirects + 1):
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                raise TimeoutError(f"总超时 {total_timeout:.1f}s")
            req_timeout = min(timeout, deadline - now) if deadline is not None else timeout
            with client.stream("GET", current, headers=headers,
                               timeout=max(0.1, req_timeout)) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    remaining = deadline - time.monotonic() if deadline is not None else timeout
                    current = validate_public_url(
                        urljoin(current, resp.headers["location"]),
                        dns_timeout=max(0.1, remaining),
                    )
                    continue

                resp.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                truncated = False
                for chunk in resp.iter_bytes():
                    if deadline is not None and time.monotonic() > deadline:
                        raise TimeoutError(f"总超时 {total_timeout:.1f}s")
                    room = max_bytes - total
                    if len(chunk) >= room:
                        chunks.append(chunk[:room])
                        truncated = len(chunk) > room
                        break
                    chunks.append(chunk)
                    total += len(chunk)

                body = b"".join(chunks)
                content_type = resp.headers.get("content-type", "")
                return SafeResponse(
                    status_code=resp.status_code,
                    headers=dict(resp.headers),
                    text=_decode_body(body, content_type),
                    url=current,
                    truncated=truncated,
                    content=body,
                )

        raise UnsafeURLError(f"重定向次数超过上限 {max_redirects}: {url}")
