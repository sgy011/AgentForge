"""services package"""
try:
    import _boot_codecs  # noqa: F401
except Exception:
    pass
try:
    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()
except Exception as e:
    print(f"services codec_fix skip: {e}")
