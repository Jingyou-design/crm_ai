import os

# Some Windows shells expose a NO_PROXY value containing "[::1]", which httpx
# cannot parse as a URL pattern. Keep test HTTP clients independent of it.
for _key in ("NO_PROXY", "no_proxy"):
    _value = os.environ.get(_key, "")
    if "[::1]" in _value:
        os.environ[_key] = "localhost,127.0.0.1"
