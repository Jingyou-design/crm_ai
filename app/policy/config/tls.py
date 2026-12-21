import ssl
from pathlib import Path

import httpx


def create_crawler_ssl_context() -> ssl.SSLContext:
    context = httpx.create_ssl_context()
    context.load_verify_locations(
        cafile=Path(__file__).parent / "certificates" / "cfca-ov-oca.pem"
    )
    # 补齐中间证书，但仍要求证书链终止于受信任的根证书。
    context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    return context
