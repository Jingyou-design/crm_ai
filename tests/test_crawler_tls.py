import hashlib
import os
import ssl
from pathlib import Path
from unittest.mock import patch

from app.policy.config.tls import create_crawler_ssl_context


def test_intermediate_is_available_but_cannot_replace_a_trusted_root() -> None:
    with patch.dict(os.environ, {"SSL_CERT_FILE": "", "SSL_CERT_DIR": ""}):
        context = create_crawler_ssl_context()

    fingerprints = {
        hashlib.sha256(certificate).hexdigest()
        for certificate in context.get_ca_certs(binary_form=True)
    }
    assert (
        "f07bbbde076f9b40c57cc4befede97ca1f53b9ae147f035d284cbf53f3432fb8"
        in fingerprints
    )
    assert (
        "5cc3d78e4e1d5e45547a04e6873e64f90cf9536d1ccc2ef800f355c4c5fd70fd"
        in fingerprints
    )
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.verify_flags & ssl.VERIFY_X509_STRICT
    assert not context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN


def test_explicit_ca_configuration_is_preserved() -> None:
    certificate = (
        Path(__file__).parents[1] / "app/policy/config/certificates/cfca-ov-oca.pem"
    )
    with patch.dict(
        os.environ, {"SSL_CERT_FILE": str(certificate), "SSL_CERT_DIR": ""}
    ):
        context = create_crawler_ssl_context()

    # 自定义证书库没有根证书时，不应偷偷恢复默认信任库或信任中间证书。
    assert len(context.get_ca_certs()) == 1
    assert not context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
