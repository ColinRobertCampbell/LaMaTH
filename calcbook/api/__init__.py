"""calcbook.api package.
+
+`app` is resolved lazily so that importing a submodule (charts,
+plotkinds, app) from inside app.py never hits a half-initialised
+package. See the ImportError at app.py:38 ("cannot import name
+'charts' from partially initialized module 'calcbook.api'").
+"""


def __getattr__(name):
    if name == "app":
        from .app import app
        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = ["app"]
