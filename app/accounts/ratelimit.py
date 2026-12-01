"""DB キャッシュを使った固定窓の回数制限 (複数インスタンスで共有される)。"""
import hashlib

from django.conf import settings
from django.core.cache import cache


def client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    n = settings.TRUSTED_PROXY_COUNT
    if parts and n > 0 and len(parts) >= n:
        return parts[-n]
    return request.META.get("REMOTE_ADDR", "")


def hit(kind, ident):
    """1回分を数え、上限を超えていれば False を返す。ident はハッシュしてキャッシュのキーにする。"""
    limit, window = settings.RATE_LIMITS[kind]
    key = "rl:%s:%s" % (kind, hashlib.sha256(str(ident).encode()).hexdigest()[:32])
    if cache.add(key, 1, timeout=window):
        return True
    try:
        n = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)
        return True
    return n <= limit
