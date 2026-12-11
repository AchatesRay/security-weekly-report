import time
import unittest
from unittest import mock

try:
    import pipeline.utils as utils
    from pipeline.utils import UnsafeURLError, safe_get, validate_public_url
    HAS_DEPS = True
except ModuleNotFoundError:
    HAS_DEPS = False


@unittest.skipUnless(HAS_DEPS, "本地未安装 httpx 等管道依赖")
class DnsTimeoutTest(unittest.TestCase):
    def test_dns_resolution_has_hard_timeout(self):
        def slow_getaddrinfo(*args, **kwargs):
            time.sleep(2)
            return []

        started = time.monotonic()
        with mock.patch.object(utils.socket, "getaddrinfo", side_effect=slow_getaddrinfo):
            with self.assertRaises(UnsafeURLError) as ctx:
                validate_public_url("http://slow-dns.example.invalid/", dns_timeout=0.2)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5)
        self.assertIn("域名解析超时", str(ctx.exception))

    def test_total_timeout_wraps_whole_request(self):
        def slow_request(*args, **kwargs):
            time.sleep(2)

        started = time.monotonic()
        with mock.patch.object(utils, "_safe_get_impl", side_effect=slow_request):
            with self.assertRaises(TimeoutError) as ctx:
                safe_get("http://slow.example.invalid/", timeout=8, total_timeout=0.1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5)
        self.assertIn("总超时", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
