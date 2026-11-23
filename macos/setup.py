from setuptools import setup

setup(
    app=["kb_app.py"],
    options={
        "py2app": {
            "plist": {
                "CFBundleName": "kb",
                "CFBundleDisplayName": "kb",
                "CFBundleIdentifier": "local.personal-kb.app",
            }
        }
    },
)
