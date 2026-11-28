"""Safe renderer for Appam's declarative Android UI preview manifest."""
from __future__ import annotations

import html
import json
import re
from typing import Any

MAX_PREVIEW_BYTES = 64 * 1024
MAX_SCREENS = 8
MAX_COMPONENTS = 80
ALLOWED_COMPONENTS = {"heading", "text", "button", "card", "input", "list", "divider", "spacer"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
COLOR = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?$")


class PreviewManifestError(ValueError):
    pass


def _plain_text(value: Any, field: str, maximum: int = 240) -> str:
    if not isinstance(value, str):
        raise PreviewManifestError(f"{field} must be text.")
    result = value.strip()
    if not result or len(result) > maximum:
        raise PreviewManifestError(f"{field} must contain 1 to {maximum} characters.")
    return result


def _color(value: Any, fallback: str) -> str:
    if value is None:
        return fallback
    if not isinstance(value, str) or not COLOR.fullmatch(value):
        raise PreviewManifestError("Preview colors must be hex color values.")
    return value


def _component(item: Any) -> dict:
    if not isinstance(item, dict):
        raise PreviewManifestError("Every preview component must be an object.")
    kind = item.get("type")
    if kind not in ALLOWED_COMPONENTS:
        raise PreviewManifestError(f"Unsupported preview component type: {kind!r}.")
    result = {"type": kind}
    if kind in {"heading", "text", "button", "card"}:
        result["text"] = _plain_text(item.get("text"), f"{kind}.text")
    if kind == "card":
        result["detail"] = _plain_text(item.get("detail", "Tap to explore"), "card.detail")
    if kind == "button":
        target = item.get("target")
        if target is not None:
            if not isinstance(target, str) or not SLUG.fullmatch(target):
                raise PreviewManifestError("Button target must be a valid screen ID.")
            result["target"] = target
    if kind == "input":
        result["placeholder"] = _plain_text(item.get("placeholder", "Type here"), "input.placeholder", 100)
        result["label"] = _plain_text(item.get("label", "Input"), "input.label", 80)
    if kind == "list":
        values = item.get("items")
        if not isinstance(values, list) or not 1 <= len(values) <= 12:
            raise PreviewManifestError("List components require between 1 and 12 items.")
        result["items"] = [_plain_text(value, "list item", 120) for value in values]
    if kind == "spacer":
        height = item.get("height", 12)
        if not isinstance(height, int) or isinstance(height, bool) or not 0 <= height <= 80:
            raise PreviewManifestError("Spacer height must be an integer from 0 to 80.")
        result["height"] = height
    return result


def build_preview_manifest(files: dict, project_name: str) -> dict:
    raw_entry = files.get("appam.preview.json")
    if raw_entry is None:
        # Older workspaces remain previewable, but are clearly shown as a
        # connection placeholder rather than pretending to execute Kotlin APKs.
        return {
            "schema_version": 1,
            "app": {"name": project_name or "Appam project", "theme": "light",
                    "primary_color": "#526fe8", "background_color": "#f4f6fb",
                    "text_color": "#18243a"},
            "screens": [{
                "id": "preview",
                "title": project_name or "Appam project",
                "components": [
                    {"type": "heading", "text": project_name or "Your Android app"},
                    {"type": "text", "text": "Live Preview is connected to your saved workspace."},
                    {"type": "card", "text": "Add appam.preview.json", "detail": "Define screens and components to show the app design here."},
                    {"type": "text", "text": "This design preview does not execute the Android APK."},
                ],
            }],
            "source": "workspace-fallback",
        }
    if not isinstance(raw_entry, dict) or not isinstance(raw_entry.get("content"), str):
        raise PreviewManifestError("appam.preview.json must be a UTF-8 JSON workspace file.")
    content = raw_entry["content"]
    if len(content.encode("utf-8")) > MAX_PREVIEW_BYTES:
        raise PreviewManifestError("appam.preview.json exceeds the 64 KiB preview limit.")
    try:
        source = json.loads(content)
    except json.JSONDecodeError as exc:
        raise PreviewManifestError("appam.preview.json contains invalid JSON.") from exc
    if not isinstance(source, dict) or source.get("schema_version") != 1:
        raise PreviewManifestError("Preview schema_version must be 1.")
    app_data = source.get("app")
    if not isinstance(app_data, dict):
        raise PreviewManifestError("Preview manifest must contain an app object.")
    name = _plain_text(app_data.get("name", project_name), "app.name", 80)
    theme = app_data.get("theme", "light")
    if theme not in ("light", "dark"):
        raise PreviewManifestError("app.theme must be light or dark.")
    app_view = {
        "name": name,
        "theme": theme,
        "primary_color": _color(app_data.get("primary_color"), "#526fe8"),
        "background_color": _color(app_data.get("background_color"), "#f4f6fb" if theme == "light" else "#101827"),
        "text_color": _color(app_data.get("text_color"), "#18243a" if theme == "light" else "#edf2fb"),
    }
    screens_data = source.get("screens")
    if not isinstance(screens_data, list) or not 1 <= len(screens_data) <= MAX_SCREENS:
        raise PreviewManifestError(f"Preview must contain between 1 and {MAX_SCREENS} screens.")
    screens = []
    seen_ids = set()
    component_total = 0
    for screen in screens_data:
        if not isinstance(screen, dict):
            raise PreviewManifestError("Every preview screen must be an object.")
        screen_id = screen.get("id")
        if not isinstance(screen_id, str) or not SLUG.fullmatch(screen_id) or screen_id in seen_ids:
            raise PreviewManifestError("Screen IDs must be unique lowercase slugs.")
        seen_ids.add(screen_id)
        title = _plain_text(screen.get("title"), "screen.title", 80)
        components_data = screen.get("components", [])
        if not isinstance(components_data, list) or len(components_data) > MAX_COMPONENTS:
            raise PreviewManifestError("Screen components exceed the configured limit.")
        components = [_component(item) for item in components_data]
        component_total += len(components)
        screens.append({"id": screen_id, "title": title, "components": components})
    if component_total > MAX_COMPONENTS:
        raise PreviewManifestError("Preview contains too many components.")
    for screen in screens:
        for component in screen["components"]:
            if component.get("target") and component["target"] not in seen_ids:
                raise PreviewManifestError("Button target references an unknown screen.")
    return {"schema_version": 1, "app": app_view, "screens": screens, "source": "appam.preview.json"}


def _render_component(item: dict) -> str:
    kind = item["type"]
    if kind == "heading":
        return f'<h2 class="heading">{html.escape(item["text"])}</h2>'
    if kind == "text":
        return f'<p class="copy">{html.escape(item["text"])}</p>'
    if kind == "button":
        label = html.escape(item["text"])
        target = item.get("target")
        if target:
            return f'<a class="button" href="#screen-{html.escape(target)}">{label}</a>'
        return f'<button class="button" type="button" disabled>{label}</button>'
    if kind == "card":
        return f'<article class="card"><strong>{html.escape(item["text"])}</strong><p>{html.escape(item["detail"])}</p></article>'
    if kind == "input":
        return (
            f'<label class="field"><span>{html.escape(item["label"])}</span>'
            f'<input type="text" placeholder="{html.escape(item["placeholder"], quote=True)}" readonly></label>'
        )
    if kind == "list":
        values = "".join(f"<li>{html.escape(value)}</li>" for value in item["items"])
        return f'<ul class="list">{values}</ul>'
    if kind == "divider":
        return '<hr class="divider">'
    if kind == "spacer":
        return f'<div aria-hidden="true" style="height:{item["height"]}px"></div>'
    raise PreviewManifestError("Unsupported component.")


def render_document(manifest: dict, device: str = "phone") -> str:
    if device not in ("phone", "tablet"):
        raise PreviewManifestError("Unsupported preview device.")
    app = manifest["app"]
    primary = app["primary_color"]
    background = app["background_color"]
    foreground = app["text_color"]
    is_dark = app["theme"] == "dark"
    panels = []
    for index, screen in enumerate(manifest["screens"]):
        components = "".join(_render_component(item) for item in screen["components"])
        panels.append(
            f'<section class="screen" id="screen-{html.escape(screen["id"])}">'
            f'<header class="appbar"><span>{html.escape(app["name"])}</span>'
            f'<small>{index + 1}/{len(manifest["screens"])}</small></header>'
            f'<h1>{html.escape(screen["title"])}</h1>{components}</section>'
        )
    navigation = ""
    if len(panels) > 1:
        links = "".join(
            f'<a href="#screen-{html.escape(screen["id"])}">{html.escape(screen["title"])}</a>'
            for screen in manifest["screens"]
        )
        navigation = f'<nav aria-label="Preview screens">{links}</nav>'
    width = "min(100%, 900px)" if device == "tablet" else "100%"
    surface = "#ffffff" if not is_dark else "#172235"
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none'; script-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
<title>{html.escape(app["name"])} · Appam Preview</title>
<style>
*{{box-sizing:border-box}}html,body{{margin:0;min-height:100%;font-family:Arial,Tahoma,sans-serif;background:{background};color:{foreground}}}
body{{width:{width};margin:0 auto;padding:0 0 24px;overflow:auto}}.appbar{{height:54px;display:flex;align-items:center;justify-content:space-between;font-weight:700;border-bottom:1px solid color-mix(in srgb,{foreground} 12%,transparent);margin-bottom:18px}}.appbar small{{font-size:11px;opacity:.55}}
.screen{{padding:12px 16px 20px;min-height:100vh;scroll-margin-top:0}}h1{{font-size:22px;margin:0 0 18px;line-height:1.5}}.heading{{font-size:20px;line-height:1.5;margin:16px 0 8px}}.copy{{font-size:14px;line-height:1.9;opacity:.82;margin:8px 0 14px}}
.card{{background:{surface};border:1px solid color-mix(in srgb,{foreground} 10%,transparent);border-radius:15px;padding:16px;margin:12px 0;box-shadow:0 4px 16px #0000000a}}.card strong{{font-size:15px}}.card p{{margin:7px 0 0;font-size:13px;opacity:.7;line-height:1.7}}
.button{{display:block;width:100%;border:0;border-radius:12px;background:{primary};color:#fff;text-align:center;text-decoration:none;padding:13px 16px;font-size:14px;font-weight:700;margin:12px 0;cursor:default}}.field{{display:block;margin:14px 0}}.field span{{display:block;font-size:12px;margin-bottom:6px;opacity:.7}}.field input{{width:100%;border:1px solid color-mix(in srgb,{foreground} 20%,transparent);border-radius:10px;padding:12px;background:{surface};color:{foreground};font-size:14px}}
.list{{padding-right:22px;line-height:2.1;font-size:14px}}.divider{{border:0;border-top:1px solid color-mix(in srgb,{foreground} 15%,transparent);margin:16px 0}}nav{{position:sticky;bottom:0;display:flex;gap:8px;overflow:auto;background:{surface};padding:10px;border-top:1px solid color-mix(in srgb,{foreground} 12%,transparent)}}nav a{{white-space:nowrap;text-decoration:none;color:{primary};border:1px solid color-mix(in srgb,{primary} 30%,transparent);border-radius:20px;padding:7px 12px;font-size:11px}}
</style></head><body>{''.join(panels)}{navigation}</body></html>"""
