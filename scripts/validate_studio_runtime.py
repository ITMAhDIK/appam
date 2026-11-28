from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
studio = (ROOT / "studio.html").read_text(encoding="utf-8")
client = (ROOT / "assets/js/studio.js").read_text(encoding="utf-8")
preview = (ROOT / "backend/preview/app.py").read_text(encoding="utf-8")

required_studio = (
    'data-runtime-tab="design"',
    'data-runtime-tab="emulator"',
    'id="emulatorUnavailable"',
)
required_client = (
    'checkEmulatorCapabilities',
    'runtimeCapabilities.android_emulator',
    'runtimeCapabilities.apk_execution',
    'runtimeCapabilities.screen_stream',
    'runtimeCapabilities.touch_input',
    'حالت طراحی · بدون اجرای APK',
)
required_preview = (
    '"preview_mode": "design"',
    '"android_emulator": False',
    '"apk_execution": False',
    '/v1/runtime/capabilities',
)
for token in required_studio:
    assert token in studio, f"Studio is missing runtime UI token: {token}"
for token in required_client:
    assert token in client, f"Studio client is missing runtime guard: {token}"
for token in required_preview:
    assert token in preview, f"Preview Engine is missing capability declaration: {token}"

print("Studio runtime separation validation passed.")
